# pynq-zcu216 — PYNQ 4.0.0 (`Verona`) Image Builder & Programmer for AMD/Xilinx ZCU216

Reproducible, rootless image builder and fast SD-card flasher for running **PYNQ 4.0.0 (`Verona`, Linux 6.12.40, Ubuntu 24.04, Python 3.12.3)** with **built-in RFSoC Multi-Tile Synchronization (MTS)** on the **AMD/Xilinx ZCU216 (`XCZU49DR-2FFVF1760E`)**.

---

## Why This Works Cleanly

Official `Xilinx/RFSoC-PYNQ` v4.0.0 (`Verona`) publishes prebuilt SD images for ZCU208, ZCU111, and RFSoC 4x2 — and **already includes RFSoC MTS (`xrfdc` `mts_dac_config` / `mts_adc_config` + `xrfclk` CLK104 profiles)** out of the box.

Per official AMD `Xilinx/soc-prebuilt-firmware` (`xilinx_v2026.2`), ZCU208 and ZCU216 share an **identical PS/DDR4/MIO/I2C/GEM3/SDHCI/CLK104/ClockMatrix (`8A34001`) boot chain** (`fsbl.elf`, `pmufw.elf`, and `bl31.elf` are bit-for-bit identical). The only boot-image differences are in the Linux/U-Boot Device Tree (`system.dtb` + both embedded DTB copies inside `BOOT.BIN`), `BOOT.BIN` UDF board tag, `extlinux.conf`, and `REVISION`:

- `compatible`: `"xlnx,zynqmp-zcu216-revA"`, `"xlnx,zynqmp-zcu216"`, `"xlnx,zynqmp"`
- `model`: `"ZynqMP ZCU216 RevA"`
- `board`: `"zcu216"`
- `device_id`: `"xczu49dr"`
- `chosen/pynq_board`: `"ZCU216"` (auto-exports `BOARD=ZCU216` via `/etc/profile.d/boardname.sh`)
- `tca6416@20` `gpio-line-names`: removes ZCU208-only `DAC_AVTT_VOUT_SEL`
- Preserves `__symbols__`, full `78,602`-byte FDT fixup headroom, `zocl`, `xlnk`, `fabric@A0000000`, 512 MiB low-2 GB `linux,cma`, `sc18is602@2f` CLK104 SPI bridge, and `phc@5b` Renesas `8A34001`.

See [`board/zcu208-to-zcu216.patch`](board/zcu208-to-zcu216.patch) for the exact unified diff.

---

## Prerequisites (Host Linux PC)

```bash
sudo apt-get update
sudo apt-get install -y device-tree-compiler mtools e2fsprogs parted python3
```

Download the official stock **PYNQ 4.0.0 (`Verona`) ZCU208** SD image (`.zip` or `.img`) from the official Xilinx PYNQ releases.

---

## Quick Start

### 1. Build the ZCU216 Image (No `sudo` Required)

```bash
# Using a local ZCU208 PYNQ 4.0.0 .zip or .img:
python3 scripts/build_zcu216_image.py \
    --source /path/to/ZCU208-4.0.0.zip \
    --output dist/ZCU216-4.0.0.img

# Or with Make:
make build SOURCE=/path/to/ZCU208-4.0.0.zip
```

To verify the DTB + `BOOT.BIN` conversion quickly without writing an 8 GB `.img`:
```bash
python3 scripts/build_zcu216_image.py --source /path/to/ZCU208-4.0.0.zip --verify-only
```

### 2. Program & Expand onto an SD Card (16 GB – 256 GB)

Insert your USB SD card reader, confirm the block device with `lsblk` (e.g., `/dev/sda`), and run:

```bash
sudo bash scripts/flash_sd.sh dist/ZCU216-4.0.0.img /dev/sda
```

`flash_sd.sh` automatically:
1. Refuses any non-USB or non-removable drive (protecting NVMe/SATA system disks).
2. Unmounts existing partitions and flashes at `16M` block speed (`dd conv=fsync status=progress`).
3. Bit-exact verifies the MBR + FAT32 boot partition (`cmp -n 105M`).
4. Expands Partition 2 (`root`) to fill the entire SD card (`parted` + `e2fsck` + `resize2fs`), updates `/home/xilinx/REVISION`, and flushes all buffers.

### 3. Boot & Verify on ZCU216

1. Set ZCU216 boot DIP switches (`SW1`) to **SD boot** (`1110` / Mode `0xE`), insert the SD card, and power on.
2. Confirm UART (`115200 8N1`) prints `Model: ZynqMP ZCU216 RevA` and boots Linux `6.12.40`.
3. Run the verification script over SSH (or locally with `--local`):
   ```bash
   python3 scripts/verify_zcu216_board.py --host 192.168.2.99
   ```

---

## ZCU216 Hardware Notes

- **FPGA part difference:** ZCU216 uses **`XCZU49DR-2FFVF1760E`** (vs ZCU208's `XCZU48DR-2FSVG1517E`). Do **not** load ZCU208 `.bit` overlays on ZCU216 — always synthesize PL bitstreams targeting `xczu49dr-ffvf1760-2-e`.
- **RF-ADC sample rate:** ZCU216 has **16× 2.5 GSPS** RF-ADCs (vs ZCU208's 8× 5.0 GSPS), so custom ZCU216 RF-ADC designs must stay at `≤ 2.5 GSPS` (e.g., `1966.08 MSPS` or `2457.6 MSPS`).
- **RFSoC MTS:** PYNQ 4.0.0 ships with MTS-enabled `xrfdc` and `xrfclk` built into `/usr/local/share/pynq-venv`; no separate MTS kernel or `xrfdc` patch is required.
