SOURCE ?= ZCU208-4.0.0.zip
OUT    ?= dist/ZCU216-4.0.0.img
DISK   ?= /dev/sda
HOST   ?= 192.168.2.99

.PHONY: help build verify-build flash verify-board clean

help:
	@echo "PYNQ 4.0.0 (Verona) for AMD/Xilinx ZCU216"
	@echo ""
	@echo "Targets:"
	@echo "  make build [SOURCE=/path/to/ZCU208-4.0.0.zip|.img] [OUT=dist/ZCU216-4.0.0.img]"
	@echo "  make verify-build [SOURCE=...]          Verify DTB/BOOT.BIN conversion without writing full 8 GB image"
	@echo "  make flash [OUT=dist/ZCU216-4.0.0.img] [DISK=/dev/sdX]  Flash & expand SD card (requires sudo)"
	@echo "  make verify-board [HOST=192.168.2.99]   Verify booted ZCU216 over SSH"
	@echo "  make clean                              Remove build/ and dist/"

build:
	python3 scripts/build_zcu216_image.py --source "$(SOURCE)" --output "$(OUT)"

verify-build:
	python3 scripts/build_zcu216_image.py --source "$(SOURCE)" --verify-only

flash:
	sudo bash scripts/flash_sd.sh "$(OUT)" "$(DISK)"

verify-board:
	python3 scripts/verify_zcu216_board.py --host "$(HOST)"

clean:
	rm -rf build dist
