#!/usr/bin/env python3
"""Reproducible PYNQ 4.0.0 (Verona) SD card image builder for AMD/Xilinx ZCU216.

Builds a ZCU216 bootable PYNQ 4.0.0 image (with built-in RFSoC MTS support from
PYNQ 4.0.0's stock xrfdc/xrfclk stack) from an official Xilinx PYNQ 4.0.0 ZCU208
image (.img or .zip) without requiring root/sudo:

1. Parses the MBR partition table to locate Partition 1 (FAT32 boot).
2. Extracts stock `system.dtb` and `BOOT.BIN` via mtools (`mcopy`).
3. Decompiles `system.dtb` with `dtc`, applies the verified AMD `xilinx_v2026.2`
   ZCU208 -> ZCU216 hardware delta (`xlnx,zynqmp-zcu216-revA`, `ZynqMP ZCU216 RevA`,
   `board = "zcu216"`, `device_id = "xczu49dr"`, `chosen/pynq_board = "ZCU216"`,
   and removing ZCU208-only `DAC_AVTT_VOUT_SEL` on `tca6416@20`), recompiles with
   `dtc -@`, and pads to the exact original `totalsize` (preserving `__symbols__`
   and full FDT fixup headroom).
4. Patches both embedded DTB copies and the UDF board string (`zcu208` -> `zcu216`)
   inside `BOOT.BIN` (FSBL, PMUFW, and BL31 are bit-for-bit identical between
   AMD ZCU208 and ZCU216).
5. Writes updated `BOOT.BIN`, `system.dtb`, `extlinux/extlinux.conf`, and `REVISION`
   into Partition 1 of the output image and writes `<output>.sha256`.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BOARD_DIR = REPO_ROOT / "board"

# Exact verified AMD xilinx_v2026.2 ZCU208 -> ZCU216 DTS substitutions.
DTS_SUBSTITUTIONS = [
    (
        'compatible = "xlnx,zynqmp-zcu208-revA\\0xlnx,zynqmp-zcu208\\0xlnx,zynqmp";',
        'compatible = "xlnx,zynqmp-zcu216-revA\\0xlnx,zynqmp-zcu216\\0xlnx,zynqmp";',
    ),
    ('model = "ZynqMP ZCU208 RevA";', 'model = "ZynqMP ZCU216 RevA";'),
    ('board = "zcu208";', 'board = "zcu216";'),
    ('device_id = "xczu48dr";', 'device_id = "xczu49dr";'),
    (
        'DAC_AVTT_VOUT_SEL\\0',
        '\\0',
    ),
    ('pynq_board = "ZCU208";', 'pynq_board = "ZCU216";'),
]


def find_tool(name: str, extra_dirs: list[Path]) -> tuple[str, dict[str, str]]:
    """Locate a required CLI tool on PATH or in fallback tool directories."""
    env = dict(os.environ)
    found = shutil.which(name)
    if found:
        return found, env
    for d in extra_dirs:
        cand = d / "usr/bin" / name
        if cand.is_file() and os.access(cand, os.X_OK):
            lib_dirs = [
                str(p)
                for p in (d / "usr/lib/x86_64-linux-gnu", d / "usr/lib", d / "lib/x86_64-linux-gnu")
                if p.is_dir()
            ]
            if lib_dirs:
                prev = env.get("LD_LIBRARY_PATH", "")
                env["LD_LIBRARY_PATH"] = ":".join(lib_dirs + ([prev] if prev else []))
            return str(cand), env
    raise SystemExit(
        f"ERROR: Required tool '{name}' not found.\n"
        f"Install prerequisites on Ubuntu/Debian:\n"
        f"  sudo apt-get update && sudo apt-get install -y device-tree-compiler mtools e2fsprogs parted"
    )


def parse_mbr_partitions(img_path: Path) -> list[dict[str, int]]:
    """Return list of MBR partitions with byte offsets and sizes."""
    with img_path.open("rb") as f:
        mbr = f.read(512)
    if len(mbr) < 512 or mbr[510:512] != b"\x55\xaa":
        raise ValueError(f"Invalid MBR boot signature in {img_path}")
    parts = []
    for idx in range(4):
        entry = mbr[446 + idx * 16 : 446 + (idx + 1) * 16]
        ptype = entry[4]
        lba_start, lba_count = struct.unpack("<II", entry[8:16])
        if ptype != 0 and lba_count > 0:
            parts.append(
                {
                    "index": idx + 1,
                    "type": ptype,
                    "start_sector": lba_start,
                    "sectors": lba_count,
                    "offset_bytes": lba_start * 512,
                    "size_bytes": lba_count * 512,
                }
            )
    if len(parts) < 2:
        raise ValueError(f"Expected >= 2 MBR partitions in {img_path}, found {len(parts)}")
    return parts


def pad_fdt(dtb_bytes: bytes, target_size: int) -> bytes:
    """Pad a compiled DTB to target_size and update the FDT header totalsize field."""
    magic, orig_size = struct.unpack(">II", dtb_bytes[:8])
    if magic != 0xD00DFEED:
        raise ValueError(f"Invalid FDT magic: {magic:#x}")
    if len(dtb_bytes) > target_size:
        raise ValueError(f"Compiled DTB ({len(dtb_bytes)} B) exceeds target size ({target_size} B)")
    buf = bytearray(dtb_bytes) + bytearray(target_size - len(dtb_bytes))
    struct.pack_into(">I", buf, 4, target_size)
    return bytes(buf)


def build_zcu216_dtb(
    zcu208_dtb: bytes, dtc_bin: str, dtc_env: dict[str, str], workdir: Path
) -> tuple[bytes, str]:
    """Decompile ZCU208 DTB, apply ZCU216 hardware delta, recompile with -@, pad, and verify."""
    target_size = len(zcu208_dtb)
    src_dtb = workdir / "zcu208-pynq4.dtb"
    src_dts = workdir / "zcu208-pynq4.dts"
    out_dts = workdir / "zcu216-pynq4.dts"
    raw_dtb = workdir / "zcu216-pynq4-raw.dtb"
    pad_dtb_path = workdir / "zcu216-pynq4-padded.dtb"
    rt_dts = workdir / "zcu216-pynq4-roundtrip.dts"

    src_dtb.write_bytes(zcu208_dtb)
    subprocess.run(
        [dtc_bin, "-I", "dtb", "-O", "dts", "-o", str(src_dts), str(src_dtb)],
        env=dtc_env,
        check=True,
        capture_output=True,
        text=True,
    )

    dts_text = src_dts.read_text(encoding="utf-8")
    for old, new in DTS_SUBSTITUTIONS:
        count = dts_text.count(old)
        if count != 1:
            raise RuntimeError(
                f"Expected exactly 1 occurrence of DTS snippet {old!r}, found {count}. "
                "Is the input image a stock PYNQ 4.0.0 ZCU208 image?"
            )
        dts_text = dts_text.replace(old, new, 1)

    # Confirm no unintended ZCU208/xczu48dr identity markers remain in the DTS.
    for forbidden in ("zcu208", "ZCU208", "xczu48dr"):
        if forbidden in dts_text:
            raise RuntimeError(f"Unexpected residual {forbidden!r} remaining in ZCU216 DTS!")

    out_dts.write_text(dts_text, encoding="utf-8")

    subprocess.run(
        [dtc_bin, "-@", "-I", "dts", "-O", "dtb", "-o", str(raw_dtb), str(out_dts)],
        env=dtc_env,
        check=True,
        capture_output=True,
        text=True,
    )
    padded = pad_fdt(raw_dtb.read_bytes(), target_size)
    pad_dtb_path.write_bytes(padded)

    # Round-trip verification with dtc to guarantee FDT structure & __symbols__ integrity.
    subprocess.run(
        [dtc_bin, "-I", "dtb", "-O", "dts", "-o", str(rt_dts), str(pad_dtb_path)],
        env=dtc_env,
        check=True,
        capture_output=True,
        text=True,
    )
    rt_text = rt_dts.read_text(encoding="utf-8")
    for must_have in (
        'model = "ZynqMP ZCU216 RevA";',
        'board = "zcu216";',
        'device_id = "xczu49dr";',
        'pynq_board = "ZCU216";',
        "__symbols__",
    ):
        if must_have not in rt_text:
            raise RuntimeError(f"Round-trip DTB verification failed: missing {must_have!r}")

    return padded, dts_text


def patch_boot_bin(boot_bin_208: bytes, dtb_208: bytes, dtb_216: bytes) -> bytes:
    """Replace both embedded DTB copies and UDF version string inside BOOT.BIN."""
    if len(dtb_208) != len(dtb_216):
        raise ValueError("Padded ZCU216 DTB length must match stock ZCU208 DTB length")
    buf = bytearray(boot_bin_208)

    # 1. Replace all embedded exact copies of system.dtb (typically 2 copies in PYNQ 4.0.0 BOOT.BIN).
    replaced_dtbs = 0
    pos = 0
    while True:
        idx = buf.find(dtb_208, pos)
        if idx == -1:
            break
        buf[idx : idx + len(dtb_216)] = dtb_216
        replaced_dtbs += 1
        pos = idx + len(dtb_216)
    if replaced_dtbs < 1:
        raise RuntimeError("Could not locate embedded ZCU208 DTB copy inside BOOT.BIN")

    # 2. Update UDF version string (`zynqmp-zcu208-` -> `zynqmp-zcu216-`).
    udf_old = b"zynqmp-zcu208-"
    udf_new = b"zynqmp-zcu216-"
    udf_count = buf.count(udf_old)
    if udf_count >= 1:
        buf = bytearray(bytes(buf).replace(udf_old, udf_new))

    # 3. Verify zero residual ZCU208 identity strings remain anywhere in BOOT.BIN.
    for forbidden in (b"zcu208", b"ZCU208"):
        if forbidden in buf:
            raise RuntimeError(f"Residual {forbidden!r} found in patched BOOT.BIN")

    print(
        f"[OK] Patched BOOT.BIN ({len(buf):,} bytes): replaced {replaced_dtbs} embedded DTB "
        f"copy/copies + {udf_count} UDF board tag(s).",
        flush=True,
    )
    return bytes(buf)


def resolve_source_image(source: Path, workdir: Path) -> Path:
    """Return path to a raw .img file, extracting from .zip if needed."""
    if not source.exists():
        raise SystemExit(f"ERROR: Source file not found: {source}")
    if source.suffix.lower() == ".img":
        return source
    if source.suffix.lower() == ".zip":
        print(f"Extracting .img from {source} ...", flush=True)
        with zipfile.ZipFile(source, "r") as zf:
            imgs = [n for n in zf.namelist() if n.lower().endswith(".img")]
            if not imgs:
                raise RuntimeError(f"No .img found inside {source}")
            member = imgs[0]
            out_img = workdir / Path(member).name
            with zf.open(member) as src_f, out_img.open("wb") as dst_f:
                shutil.copyfileobj(src_f, dst_f, length=16 * 1024 * 1024)
            print(f"[OK] Extracted {out_img.name} ({out_img.stat().st_size / (1024**3):.2f} GiB)", flush=True)
            return out_img
    raise SystemExit(f"ERROR: Unsupported source format ({source.suffix}); provide a .img or .zip")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(16 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description="Build PYNQ 4.0.0 (Verona) SD card image for ZCU216.")
    ap.add_argument(
        "--source",
        required=True,
        type=Path,
        help="Path to stock PYNQ 4.0.0 ZCU208 image (.img or .zip).",
    )
    ap.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "dist/ZCU216-4.0.0.img",
        help="Output ZCU216 .img path (default: dist/ZCU216-4.0.0.img).",
    )
    ap.add_argument(
        "--verify-only",
        action="store_true",
        help="Only extract, build, and verify ZCU216 system.dtb + BOOT.BIN without writing full .img.",
    )
    ap.add_argument(
        "--keep-workdir",
        type=Path,
        default=None,
        help="Optional directory to keep intermediate DTS/DTB/BOOT.BIN artifacts.",
    )
    ap.add_argument(
        "--tools-dir",
        type=Path,
        default=None,
        help="Optional directory containing unpacked dtc/mtools packages if not installed system-wide.",
    )
    args = ap.parse_args()

    extra_tool_dirs: list[Path] = []
    if args.tools_dir:
        td = args.tools_dir.resolve()
        extra_tool_dirs.extend([td, td / "dtc-pkg", td / "mtools-pkg"])
    dtc_bin, dtc_env = find_tool("dtc", extra_tool_dirs)
    mcopy_bin, mtools_env = find_tool("mcopy", extra_tool_dirs)

    tmp_ctx = None
    if args.keep_workdir:
        workdir = args.keep_workdir.resolve()
        workdir.mkdir(parents=True, exist_ok=True)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="pynq-zcu216-build-")
        workdir = Path(tmp_ctx.name)

    try:
        src_img = resolve_source_image(args.source.resolve(), workdir)
        parts = parse_mbr_partitions(src_img)
        p1_off = parts[0]["offset_bytes"]
        print(
            f"[OK] Source MBR: P1 (FAT32) offset={p1_off} ({parts[0]['size_bytes']//(1024*1024)} MiB), "
            f"P2 (ext4) offset={parts[1]['offset_bytes']} ({parts[1]['size_bytes']//(1024*1024)} MiB)",
            flush=True,
        )

        # Extract stock system.dtb and BOOT.BIN from Partition 1 via mcopy (zero sudo).
        p1_spec = f"{src_img}@@{p1_off}"
        stock_dtb_path = workdir / "stock-system.dtb"
        stock_boot_path = workdir / "stock-BOOT.BIN"
        for remote, local in (("::/system.dtb", stock_dtb_path), ("::/BOOT.BIN", stock_boot_path)):
            subprocess.run(
                [mcopy_bin, "-i", p1_spec, remote, str(local)],
                env=mtools_env,
                check=True,
            )

        stock_dtb = stock_dtb_path.read_bytes()
        stock_boot = stock_boot_path.read_bytes()
        print(
            f"[OK] Extracted stock system.dtb ({len(stock_dtb):,} B) and BOOT.BIN ({len(stock_boot):,} B)",
            flush=True,
        )

        zcu216_dtb, _ = build_zcu216_dtb(stock_dtb, dtc_bin, dtc_env, workdir)
        zcu216_boot = patch_boot_bin(stock_boot, stock_dtb, zcu216_dtb)

        out_dtb_path = workdir / "system.dtb"
        out_boot_path = workdir / "BOOT.BIN"
        out_dtb_path.write_bytes(zcu216_dtb)
        out_boot_path.write_bytes(zcu216_boot)

        print(f"[OK] Built ZCU216 system.dtb SHA-256: {hashlib.sha256(zcu216_dtb).hexdigest()}", flush=True)
        print(f"[OK] Built ZCU216 BOOT.BIN   SHA-256: {hashlib.sha256(zcu216_boot).hexdigest()}", flush=True)

        if args.verify_only:
            print("=== VERIFY-ONLY COMPLETE (full .img not written) ===", flush=True)
            return 0

        out_img = args.output.resolve()
        out_img.parent.mkdir(parents=True, exist_ok=True)
        print(f"Copying base image -> {out_img} ...", flush=True)
        shutil.copyfile(src_img, out_img)

        out_p1 = f"{out_img}@@{p1_off}"
        uploads = [
            (out_boot_path, "::/BOOT.BIN"),
            (out_dtb_path, "::/system.dtb"),
            (BOARD_DIR / "extlinux.conf", "::/extlinux/extlinux.conf"),
            (BOARD_DIR / "REVISION", "::/REVISION"),
        ]
        for local_file, remote_dest in uploads:
            subprocess.run(
                [mcopy_bin, "-o", "-i", out_p1, str(local_file), remote_dest],
                env=mtools_env,
                check=True,
            )
        print("[OK] Updated Partition 1 (BOOT.BIN, system.dtb, extlinux/extlinux.conf, REVISION).", flush=True)

        # Compute SHA-256 checksum
        print("Computing SHA-256 checksum ...", flush=True)
        digest = sha256_file(out_img)
        sha_path = out_img.with_suffix(out_img.suffix + ".sha256")
        sha_path.write_text(f"{digest}  {out_img.name}\n", encoding="utf-8")
        print(f"=== DONE: {out_img} ({out_img.stat().st_size / (1024**3):.2f} GiB) ===", flush=True)
        print(f"SHA-256: {digest}", flush=True)
        print(f"Flash with: sudo bash scripts/flash_sd.sh \"{out_img}\" /dev/sdX", flush=True)
        return 0
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
