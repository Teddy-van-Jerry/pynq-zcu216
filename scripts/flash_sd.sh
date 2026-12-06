#!/usr/bin/env bash
# Fast, safety-checked SD card programmer + full-card ext4 expansion for ZCU216 PYNQ 4.0.0
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMG="${1:-${REPO_ROOT}/dist/ZCU216-4.0.0.img}"
DISK="${2:-/dev/sda}"

[[ "$(id -u)" -eq 0 ]] || { echo "Run with sudo: sudo bash $0 [image.img] [/dev/sdX]" >&2; exit 1; }
[[ -f "$IMG" ]] || { echo "Image not found: $IMG" >&2; exit 1; }
[[ -b "$DISK" ]] || { echo "Block device not found: $DISK" >&2; lsblk -o NAME,SIZE,RM,TRAN,MODEL; exit 1; }

RM=$(lsblk -bdn -o RM "$DISK" | tr -d '[:space:]')
TRAN=$(lsblk -bdn -o TRAN "$DISK" | tr -d '[:space:]')
SIZE=$(lsblk -bdn -o SIZE "$DISK" | tr -d '[:space:]')
SIZE_GIB=$((SIZE / 1024 / 1024 / 1024))

if [[ "$RM" != "1" || "$TRAN" != "usb" ]]; then
    echo "REFUSING: $DISK is not a removable USB disk (RM=$RM TRAN=$TRAN)." >&2
    exit 1
fi
if (( SIZE_GIB < 14 || SIZE_GIB > 260 )); then
    echo "REFUSING: $DISK is ${SIZE_GIB} GiB (expected 16-256 GB removable USB SD card)." >&2
    lsblk -o NAME,SIZE,RM,TRAN,MODEL,LABEL "$DISK"
    exit 1
fi

echo "=== Target: $DISK (${SIZE_GIB} GiB USB removable) ==="
echo "=== Image : $IMG ==="
lsblk -o NAME,SIZE,MODEL,LABEL,MOUNTPOINTS "$DISK"

for p in "${DISK}"[0-9]*; do
    [[ -b "$p" ]] || continue
    umount "$p" 2>/dev/null || true
done

echo "=== 1/4 Flashing ZCU216 PYNQ 4.0.0 image ==="
dd if="$IMG" of="$DISK" bs=16M conv=nocreat,notrunc,fsync status=progress
blockdev --flushbufs "$DISK"

echo "=== 2/4 Fast-verifying MBR + FAT32 boot partition (first 105 MiB) ==="
cmp -n $((105 * 1024 * 1024)) "$IMG" "$DISK"
echo "[OK] MBR + FAT32 BOOT.BIN/Image/system.dtb verified bit-exact!"

echo "=== 3/4 Extending Partition 2 (root) to fill ${SIZE_GIB} GiB SD card ==="
parted -s "$DISK" resizepart 2 100%
partprobe "$DISK"
sleep 2
e2fsck -f -y "${DISK}2"
resize2fs "${DISK}2"

echo "=== 4/4 Syncing /home/xilinx/REVISION & verifying rootfs ==="
MNT=$(mktemp -d /tmp/pynq-zcu216-mnt.XXXXXX)
trap 'umount "$MNT" 2>/dev/null || true; rmdir "$MNT" 2>/dev/null || true' EXIT
mount "${DISK}2" "$MNT"
if [[ -f "${REPO_ROOT}/board/REVISION" && -d "$MNT/home/xilinx" ]]; then
    cp "${REPO_ROOT}/board/REVISION" "$MNT/home/xilinx/REVISION"
    chown 1000:1000 "$MNT/home/xilinx/REVISION" 2>/dev/null || true
fi
ls -la "$MNT/home/xilinx/REVISION" 2>/dev/null || true
sync
umount "$MNT"
rmdir "$MNT"
trap - EXIT
blockdev --flushbufs "$DISK"

echo "=== DONE! Final SD card layout: ==="
lsblk -o NAME,SIZE,FSTYPE,LABEL "${DISK}"
echo "Safe to unplug the ${SIZE_GIB} GiB SD card and boot ZCU216 (SW1 boot switches = SD: 1110 / 0xE)."
