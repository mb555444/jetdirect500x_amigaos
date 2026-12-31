# Running Amiga Workbench 1.3.2 on an HP JetDirect 500X

This started as a weekend curiosity project. An old **HP JetDirect 500X (J3265A)** print server had been collecting dust on a shelf for years, and with parallel printers long gone, I popped the case open to see what was inside. Beneath the shields sits a **Motorola 68000-class processor** paired with **2 MiB of DRAM** and **2 MiB of NOR flash** — surprisingly close to an Amiga 500, minus the custom chipset.

Naturally, the next question was: *can it boot real Kickstart 1.3 and Workbench 1.3.2?*

After a lot of digging, the answer is yes:

- The stock `J.08.60` firmware stays intact and answers telnet as usual; exiting the viewer hands control straight back to the telnet prompt.
- An unmodified **Kickstart 1.3 (34.5)** ROM is uploaded over Ethernet, relocated in RAM on the fly, and launches the authentic **"Insert Disk"** screen before booting into **Workbench 1.3.2**.
- Floppy reads from `wb132.adf` (plus an optional second drive on `DF1:`) are proxied read-only, sector by sector, over the active TCP connection.
- Screen updates are PackBits RLE-compressed and displayed in a `640×400` X11 window on the host machine.
- The mouse, keyboard, icons, drawers, overlapping windows (drag and resize cleanly), **Utilities**, **Calculator**, and the **AmigaDOS Shell** all respond on real hardware.

No Amiga ROMs, disk images, relocation tables, or HP firmware files are distributed here. Supply your own copies to build and run.

<img src="media/workbench_live.png" alt="Amiga Workbench 1.3.2 running on an HP JetDirect 500X" width="560">

[Watch the live hardware recording (`media/m4_live_demo.mp4`)](media/m4_live_demo.mp4)

## Current Status

**Supported**
- Real Kickstart 1.3 **Insert Disk** boot screen on the JetDirect's 68000, transitioning into **Workbench 1.3.2** on click.
- Full mouse and keyboard control, including dragging icons and overlapping windows without artifacts.
- Opening drawers, running **Utilities** / **Calculator**, interactive **AmigaDOS Shell**, and mounting a second floppy image via `--df1`.
- Clean return to the JetDirect telnet prompt on `Esc` or window close.

**Not supported**
- **Disk writes:** Both virtual floppy drives are write-protected, so changes aren't saved back to the ADF.
- **Audio:** There is no Paula sound hardware on the board.
- **Cycle-accurate timing:** Without CIA interrupts or a vertical blank signal, time-sensitive software and games won't behave normally.
- **Direct custom-chip access:** Software that talks straight to Amiga hardware registers or copper lists won't run.

**Where the host helps**
- Kickstart, Workbench, and the 68000 code itself execute natively on the JetDirect — nothing is CPU-emulated.
- Graphics run through a small software Blitter on the 68000; changed planar frames are compressed and sent over TCP to the X11 viewer.
- `trackdisk.device` proxies 512-byte sector reads from host ADF files, and `input.device` pulls mouse/keyboard events over the same TCP link.
- Timer and CIA interfaces are lightweight stubs tailored for AmigaDOS and Workbench.

## How the Project Happened

### Cracking the Firmware Validation

The biggest roadblock by far was simply running any code of my own on the JetDirect. The stock `J.08.60` firmware doesn't expose a debug shell, and the Boot ROM (`J.07.15`) checks every `.dld` firmware image before accepting it — flipping even one bit caused the upload to be rejected.

What dragged this out was HP's checksum: it is **completely non-standard**. Every common CRC variant came up empty. Only after pulling the validation routine straight out of the Boot ROM and reverse-engineering its 32-chunk word-wise algorithm (`firmware/jd_dld_tool.py`) could I modify firmware images and have the box actually boot them.

### Bootstrapping Control Over Telnet

With valid checksums finally achievable, I added three minimal memory commands (`mrd`, `mwr`, `jmp`) to the stock `J.08.60` telnet parser, placed the code inside trailing unused flash space, recomputed the trailer checksums, and flashed the result to the **inactive firmware bank** via SNMP-triggered TFTP. The Boot ROM itself was never altered.

Sending a 256 KiB Kickstart ROM as ASCII hex lines over `mwr` would have taken forever, so the next step was a ~1.2 KiB binary TCP bridge (`bridge/m1_bridge.c`) loaded into RAM via telnet. It intercepts the telnet receive hook in memory, suppresses the 90-second idle disconnect, keeps the JetDirect's cooperative network loop spinning, and pushes transfer speeds to roughly ~40 KiB/s write and ~132 KiB/s read. That same TCP socket doubles as the RPC channel for the Amiga session.

### Bringing Up Kickstart 1.3 and Workbench

Because the JetDirect keeps its read-only Boot ROM permanently at `0x000000–0x00FFFF`, the Amiga can't live at its normal low-memory addresses. Instead, the host uploads an **unmodified** Kickstart 1.3 (34.5) ROM to `0x8A0000`. Right before jumping into Kickstart, `amiga/m4_rom.c` verifies the ROM checksum, relocates it using SKick's `kick34005.A500.RTB`, and applies a sparse patch table generated by `amiga/reloc_kick13.py` to reroute `SysBase`, custom chips, CIA registers, and Blitter triggers.

On top of that sit a software Blitter (`amiga/blitter.c`), paravirtualized `trackdisk`/`timer`/`input`/`keyboard` devices (`amiga/m4_devs.c`), and an X11 viewer (`amiga/m4_x11.py`) speaking PackBits RLE frames.

### Smoothing Out Real-Hardware Quirks

Getting from a booting desktop to a usable Workbench meant tracking down a few stubborn bugs on the actual 68000:

- **Freezing when dropping a dragged window:** Releasing a drag caused Intuition to wait on a layer semaphore while still inside the idle hook. Moving input handling onto its own Exec task (`m4.input`) eliminated the deadlock.
- **Transparent window interiors & stack clobbering:** Two overlooked `layers.library` blit triggers had to be hooked for opaque overlaps, and `IND_WRITEEVENT` needed a separate stack so `console.device` wouldn't overwrite `dos.library`'s BCPL return frames.
- **Insert Disk lockup on mouse movement:** Ignoring cursor motion and key presses until the first click on the *Insert Disk* screen kept the input queue from blocking TCP polling before Workbench started loading.

## Hardware Constraints

- **Fixed read-only Boot ROM at `0x000000`:** Standard Amiga low-memory vectors and `$4.w` can't be written, so ROM code and loaded executables are redirected to shadow RAM.
- **No custom silicon:** Blitting, video transport, timing, and input all have to be handled in software or by the host.
- **Shared TCP link:** Screen frames, disk reads, and input events ride the same telnet connection, so dirty-frame checks and PackBits RLE do a lot of heavy lifting.
- **2 MiB RAM ceiling:** Everything — JetDirect firmware state, relocated Kickstart, virtual registers, stacks, ~509 KiB Chip RAM, and 256 KiB Fast RAM — shares that single DRAM chip.

## Requirements

- **Host:** Linux with `python3`, `pillow`, `tkinter`, `capstone`, and optionally `ffmpeg` (`libx264`) if you want `--record`.
- **Toolchain:** `gcc-m68k-linux-gnu` and `binutils-m68k-linux-gnu`.
- **Device:** HP JetDirect 500X (J3265A) running firmware with `mrd`/`mwr`/`jmp` enabled on telnet port 23.
- **User-supplied Amiga files** (place in `amiga/roms/`):

| File | Description | Expected MD5 |
|---|---|---|
| `amiga/roms/kick13.rom` | Unmodified Kickstart 1.3 r34.5 (`262,144` B) | `82a21c1890cae844b3df741f2762d48d` |
| `amiga/roms/kick34005.A500.RTB` | SKick 3.46 relocation table (`4,020` B) | `7eb13d974af0992d672b67c317a7e0a1` |
| `amiga/roms/wb132.adf` | Workbench 1.3.2 floppy image (`901,120` B) | *(standard ADF)* |

## Building and Running

```bash
# Build the TCP bridge, Amiga harness, trampolines, and patch manifest
make

# Launch the Insert Disk screen (click in the X11 window to boot Workbench)
python3 amiga/m4_x11.py --host <JETDIRECT_IP>
```

Common flags:

```bash
--mode 1                # Boot directly into the AmigaDOS Shell
--mode 2                # Skip Insert Disk and boot straight to Workbench
--mode 3                # Show Insert Disk, then boot Workbench on click (default)
--df1 /path/to/disk.adf # Attach a second floppy image as DF1:
--record demo.mp4       # Save the live 640x400 display (with cursor) to MP4
--adf /path/to/wb.adf   # Use a different DF0: Workbench ADF path
```

Environment overrides: `JETDIRECT_HOST`, `JETDIRECT_PORT`, `KICK13_ROM`, `KICK13_RTB`, `WB132_ADF`.

Standalone helpers:

```bash
JETDIRECT_HOST=<JETDIRECT_IP> python3 bridge/m1_client.py selftest
python3 firmware/jd_dld_tool.py verify /path/to/firmware.dld
```

## Safety & Disclaimer

Never overwrite the Boot ROM (`0x000000–0x00FFFF`). All firmware changes belong strictly in the application partition — verify checksums first and keep a backup of the original `.dld` file. Amiga Kickstart and Workbench remain the property of their respective copyright holders and are not included in this repository.
