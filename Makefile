CC      := m68k-linux-gnu-gcc
AS      := m68k-linux-gnu-as
LD      := m68k-linux-gnu-ld
OBJCOPY := m68k-linux-gnu-objcopy
PYTHON  := python3

CFLAGS  := -m68000 -Os -fno-tree-scev-cprop -ffreestanding -nostdlib -fno-builtin -Wall -Wextra
BUILD   := build

BRIDGE_OBJS  := $(BUILD)/m1_entry.o $(BUILD)/m1_bridge.o
HARNESS_OBJS := $(BUILD)/m4_entry.o $(BUILD)/m4_devs.o $(BUILD)/m4_main.o $(BUILD)/blitter.o $(BUILD)/m4_rom.o

.PHONY: all bridge harness patches clean

all: bridge harness patches

$(BUILD):
	mkdir -p $(BUILD)

bridge: $(BUILD)/m1_bridge.bin

$(BUILD)/m1_entry.o: bridge/m1_entry.s | $(BUILD)
	$(AS) -m68000 $< -o $@

$(BUILD)/m1_bridge.o: bridge/m1_bridge.c | $(BUILD)
	$(CC) $(CFLAGS) -c $< -o $@

$(BUILD)/m1_bridge.elf: $(BRIDGE_OBJS) bridge/m1_link.ld
	$(LD) -T bridge/m1_link.ld -o $@ $(BRIDGE_OBJS)

$(BUILD)/m1_bridge.bin: $(BUILD)/m1_bridge.elf
	$(OBJCOPY) -O binary $< $@

harness: $(BUILD)/m4_test.bin

$(BUILD)/m4_entry.o: amiga/m4_entry.s | $(BUILD)
	$(AS) -m68000 $< -o $@

$(BUILD)/m4_devs.o: amiga/m4_devs.c | $(BUILD)
	$(CC) $(CFLAGS) -c $< -o $@

$(BUILD)/m4_main.o: amiga/m4_main.c | $(BUILD)
	$(CC) $(CFLAGS) -c $< -o $@

$(BUILD)/blitter.o: amiga/blitter.c | $(BUILD)
	$(CC) $(CFLAGS) -c $< -o $@

$(BUILD)/m4_rom.o: amiga/m4_rom.c | $(BUILD)
	$(CC) $(CFLAGS) -c $< -o $@

$(BUILD)/m4_test.elf: $(HARNESS_OBJS) amiga/m3_link.ld
	$(LD) -T amiga/m3_link.ld -o $@ $(HARNESS_OBJS)

$(BUILD)/m4_test.bin: $(BUILD)/m4_test.elf
	$(OBJCOPY) -O binary $< $@

patches: $(BUILD)/kick13_runtime_patches.bin $(BUILD)/tramp_89ff00.bin

$(BUILD)/kick13_runtime_patches.bin $(BUILD)/tramp_89ff00.bin: amiga/reloc_kick13.py | $(BUILD)
	$(PYTHON) amiga/reloc_kick13.py

clean:
	rm -rf $(BUILD)
