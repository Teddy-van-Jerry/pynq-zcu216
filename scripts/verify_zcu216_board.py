#!/usr/bin/env python3
"""First-boot verification helper for ZCU216 running PYNQ 4.0.0 (Verona).

Can be run directly on the ZCU216 (`python3 verify_zcu216_board.py --local`) or
from a host PC over SSH (`python3 verify_zcu216_board.py --host 192.168.2.99`).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys

REMOTE_CHECK = r"""
import glob, json, os, platform, subprocess
from pathlib import Path

def read_dt(rel):
    p = Path('/proc/device-tree') / rel
    return p.read_bytes().rstrip(b'\x00').decode(errors='replace') if p.exists() else None

pynq_info = {}
try:
    out = subprocess.check_output(
        ['/usr/local/share/pynq-venv/bin/python3', '-c',
         'import json, pynq, xrfdc, xrfclk; '
         'print(json.dumps({'
         '"pynq_version": pynq.__version__, '
         '"has_mts_dac": hasattr(xrfdc.RFdc, "mts_dac_config"), '
         '"has_mts_adc": hasattr(xrfdc.RFdc, "mts_adc_config"), '
         '"xrfclk_file": xrfclk.__file__}))'],
        text=True, timeout=30
    )
    pynq_info = json.loads(out)
except Exception as exc:
    pynq_info = {'error': repr(exc)}

res = {
    'kernel': platform.release(),
    'dt_model': read_dt('model'),
    'dt_board': read_dt('board'),
    'dt_device_id': read_dt('device_id'),
    'dt_pynq_board': read_dt('chosen/pynq_board'),
    'env_BOARD': os.environ.get('BOARD'),
    'zocl_nodes': sorted(glob.glob('/dev/dri/renderD*')),
    'spi_devices': sorted(p.name for p in Path('/sys/bus/spi/devices').iterdir()) if Path('/sys/bus/spi/devices').exists() else [],
    'df_root': subprocess.check_output(['df', '-h', '/'], text=True).splitlines()[-1],
    'pynq': pynq_info,
}
print(json.dumps(res, indent=2))
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify booted ZCU216 PYNQ 4.0.0 board.")
    ap.add_argument("--local", action="store_true", help="Run directly on the ZCU216.")
    ap.add_argument("--host", default="192.168.2.99", help="ZCU216 SSH host/IP.")
    ap.add_argument("--user", default="xilinx", help="SSH username (default: xilinx).")
    args = ap.parse_args()

    if args.local:
        proc = subprocess.run([sys.executable, "-c", REMOTE_CHECK], capture_output=True, text=True, check=True)
    else:
        proc = subprocess.run(
            ["ssh", f"{args.user}@{args.host}", "bash -lc 'python3 -c " + repr(REMOTE_CHECK) + "'"],
            capture_output=True,
            text=True,
            check=True,
        )

    data = json.loads(proc.stdout)
    print(json.dumps(data, indent=2))

    checks = [
        ("ZCU216 DT model", data.get("dt_model") == "ZynqMP ZCU216 RevA"),
        ("ZCU216 device_id (xczu49dr)", data.get("dt_device_id") == "xczu49dr"),
        ("chosen/pynq_board == ZCU216", data.get("dt_pynq_board") == "ZCU216"),
        ("zocl DRI node present", bool(data.get("zocl_nodes"))),
        ("CLK104 SPI devices present", bool(data.get("spi_devices"))),
        ("PYNQ 4.0.0 installed", str(data.get("pynq", {}).get("pynq_version", "")).startswith("4.0")),
        ("Built-in RFSoC MTS DAC/ADC APIs", bool(data.get("pynq", {}).get("has_mts_dac")) and bool(data.get("pynq", {}).get("has_mts_adc"))),
    ]
    print("\n=== Verification Checklist ===")
    failed = 0
    for label, ok in checks:
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}")
        if not ok:
            failed += 1
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
