#!/usr/bin/env python3
"""Interactive X11 runner: Amiga Kickstart 1.3 + Workbench 1.3.2 on HP JetDirect 500X.

Streams planar framebuffer updates (M2FC PackBits RLE / M2FB raw), proxies
DF0:/DF1: floppy sectors (M2DR/M2DS), and forwards mouse/keyboard events (M2IN/M2IR)
over the binary TCP bridge.
"""

import argparse
import os
import queue
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from PIL import Image, ImageDraw

HERE       = Path(__file__).resolve().parent
ROOT       = HERE.parent
BUILD_DIR  = ROOT / "build"
sys.path.insert(0, str(ROOT / "bridge"))
import m1_client as m1
from rom_runtime import load_runtime_images, ROMDATA_ADDR

TRAMP_BIN  = BUILD_DIR / "tramp_89ff00.bin"
M4_BIN     = BUILD_DIR / "m4_test.bin"
ADF_PATH   = Path(os.environ.get("WB132_ADF", str(HERE / "roms" / "wb132.adf")))
OUT_PNG    = BUILD_DIR / "m4_live.png"

RPC_TABLE  = 0x008E8800
WIN_W      = 640
WIN_H      = 400
PAL_WB13   = [(0, 85, 170), (255, 255, 255), (0, 0, 0), (255, 136, 0)]
PAL_STRAP  = [(255, 255, 255), (0, 0, 0), (119, 119, 204), (187, 187, 187)]

# X11 keysym -> Amiga US rawkey code (0x00..0x7F)
X11_TO_AMIGA = {
    "grave": 0x00, "1": 0x01, "2": 0x02, "3": 0x03, "4": 0x04, "5": 0x05,
    "6": 0x06, "7": 0x07, "8": 0x08, "9": 0x09, "0": 0x0A, "minus": 0x0B,
    "equal": 0x0C, "backslash": 0x0D,
    "q": 0x10, "w": 0x11, "e": 0x12, "r": 0x13, "t": 0x14, "y": 0x15,
    "u": 0x16, "i": 0x17, "o": 0x18, "p": 0x19, "bracketleft": 0x1A,
    "bracketright": 0x1B,
    "a": 0x20, "s": 0x21, "d": 0x22, "f": 0x23, "g": 0x24, "h": 0x25,
    "j": 0x26, "k": 0x27, "l": 0x28, "semicolon": 0x29, "apostrophe": 0x2A,
    "z": 0x31, "x": 0x32, "c": 0x33, "v": 0x34, "b": 0x35, "n": 0x36,
    "m": 0x37, "comma": 0x38, "period": 0x39, "slash": 0x3A,
    "space": 0x40, "BackSpace": 0x41, "Tab": 0x42, "Return": 0x44,
    "Escape": 0x45, "Delete": 0x46,
    "Up": 0x4C, "Down": 0x4D, "Right": 0x4E, "Left": 0x4F,
    "Shift_L": 0x60, "Shift_R": 0x61, "Control_L": 0x63, "Control_R": 0x63,
    "Alt_L": 0x64, "Alt_R": 0x65,
}
SHIFTED_CHARS = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6",
    "&": "7", "*": "8", "(": "9", ")": "0", "_": "minus", "+": "equal",
    "|": "backslash", "{": "bracketleft", "}": "bracketright",
    ":": "semicolon", '"': "apostrophe", "<": "comma", ">": "period",
    "?": "slash", "~": "grave",
}


def ascii_to_amiga_events(text: str):
    evs = []
    for ch in text:
        if ch in ("\n", "\r"):
            evs.append(("K", 0x44)); evs.append(("k", 0x44))
        elif ch == " ":
            evs.append(("K", 0x40)); evs.append(("k", 0x40))
        elif ch in SHIFTED_CHARS:
            rc = X11_TO_AMIGA[SHIFTED_CHARS[ch]]
            evs.extend([("K", 0x60), ("K", rc), ("k", rc), ("k", 0x60)])
        elif "A" <= ch <= "Z":
            rc = X11_TO_AMIGA[ch.lower()]
            evs.extend([("K", 0x60), ("K", rc), ("k", rc), ("k", 0x60)])
        elif ch in X11_TO_AMIGA:
            rc = X11_TO_AMIGA[ch]
            evs.append(("K", rc)); evs.append(("k", rc))
    return evs


def planar_to_image(pl0: bytes, pl1: bytes, bpr: int = 80) -> Image.Image:
    h = len(pl0) // bpr
    w = bpr * 8
    pal = PAL_STRAP if w == 320 else PAL_WB13
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        row = y * bpr
        for x in range(w):
            bi = row + (x >> 3)
            m = 0x80 >> (x & 7)
            c = (1 if (pl0[bi] & m) else 0) | (2 if (pl1[bi] & m) else 0)
            px[x, y] = pal[c]
    return img


def unpack_packbits(rle: bytes) -> bytes:
    out = bytearray()
    i = 0
    n = len(rle)
    while i < n:
        h = rle[i]; i += 1
        if h >= 128:
            out.extend(bytes([rle[i]]) * (257 - h)); i += 1
        else:
            cnt = h + 1
            out.extend(rle[i : i + cnt]); i += cnt
    return bytes(out)


def run_rpc_session(ev_queue: "queue.Queue", on_frame, stop_evt: threading.Event,
                    scripted_cmd=None, mode: int = 1, df1_path=None, mouse_script=None,
                    host: str = None, adf_path: str = None):
    kick, romdata = load_runtime_images()
    tramp = TRAMP_BIN.read_bytes()
    m4    = M4_BIN.read_bytes()
    adf   = Path(adf_path or ADF_PATH).read_bytes()
    adf1  = Path(df1_path).read_bytes() if df1_path else None

    s = m1.connect_and_start(host=host or m1.DEFAULT_HOST)
    try:
        m1.cmd_ping(s)
        t0 = time.monotonic()
        m1.cmd_write(s, 0x008A0000, kick)
        print(f"Uploaded unmodified Kickstart 1.3 ({len(kick)} B) @ 0x8A0000 in {time.monotonic()-t0:.2f}s")
        m1.cmd_write(s, ROMDATA_ADDR, romdata)
        print(f"Uploaded SKick RTB + runtime patches ({len(romdata)} B) @ {ROMDATA_ADDR:#x}")
        m1.cmd_write(s, 0x0089FF00, tramp)
        m1.cmd_write(s, 0x008F0000, m4)
        print(f"Uploaded trampolines ({len(tramp)} B) + M4 harness ({len(m4)} B)")

        boot_arg = RPC_TABLE | (mode & 0xF) | (0x10 if adf1 is not None else 0)
        labels = {1: "AmigaDOS Shell", 2: "Workbench 1.3.2", 3: "Insert Disk -> Workbench 1.3.2"}
        label = labels.get(mode, f"mode {mode}")
        print(f"Booting real Kickstart 1.3 {label} (DF0:=wb132.adf, arg={boot_arg:#x})...")
        s.sendall(struct.pack(">BII", 0x04, 0x008F0000, boot_arg))

        sectors = 0
        frames = 0
        polls = 0
        cmd_sent = False
        cmd_done_poll = None
        pending_recs = []
        m_steps = [s.strip() for s in mouse_script.split(";") if s.strip()] if mouse_script else []
        m_idx = 0
        m_wait_until_poll = 0

        while True:
            tag = m1.recv_exact(s, 4, timeout=60.0)
            if tag == b"M2DR":
                sec, ln = struct.unpack(">IH", m1.recv_exact(s, 6, timeout=10.0))
                unit = (sec >> 24) & 0xFF
                blk  = sec & 0xFFFFFF
                off  = blk * 512
                img_bytes = adf1 if (unit == 1 and adf1 is not None) else adf
                data = img_bytes[off : off + ln]
                if len(data) < ln:
                    data = data + bytes(ln - len(data))
                s.sendall(b"M2DS" + struct.pack(">IH", sec, ln) + data)
                sectors += 1
            elif tag == b"M2FC":
                psz, rlen = struct.unpack(">II", m1.recv_exact(s, 8, timeout=10.0))
                rle = m1.recv_exact(s, rlen, timeout=15.0)
                raw = unpack_packbits(rle)
                pl0, pl1 = raw[:psz], raw[psz : 2 * psz]
                frames += 1
                img = planar_to_image(pl0, pl1, 80 if psz >= 16000 else 40)
                img.save(OUT_PNG)
                if mouse_script:
                    img.save(BUILD_DIR / f"live_fc_{frames:02d}.png")
                print(f"  [FC #{frames}] {img.width}x{img.height} ({rlen}/{2*psz} B) sectors={sectors} polls={polls}")
                if on_frame:
                    on_frame(img)
            elif tag == b"M2FB":
                psz = struct.unpack(">I", m1.recv_exact(s, 4, timeout=10.0))[0]
                pl0 = m1.recv_exact(s, psz, timeout=15.0)
                pl1 = m1.recv_exact(s, psz, timeout=15.0)
                frames += 1
                img = planar_to_image(pl0, pl1, 80 if psz >= 16000 else 40)
                img.save(OUT_PNG)
                print(f"  [FB #{frames}] {img.width}x{img.height} ({2*psz} B) sectors={sectors} polls={polls}")
                if on_frame:
                    on_frame(img)
            elif tag == b"M2IN":
                polls += 1
                if (mouse_script and (polls % 50 == 0)) or (polls % 200 == 0):
                    print(f"  [POLL {polls}] frames={frames} sectors={sectors}")
                # Drain any queued host events
                while len(pending_recs) < 16:
                    try:
                        pending_recs.append(ev_queue.get_nowait())
                    except queue.Empty:
                        break
                if scripted_cmd and frames >= 1 and not cmd_sent:
                    cmd_sent = True
                    print(f"  [SCRIPT] typing {scripted_cmd!r} into AmigaDOS Shell...")
                    pending_recs.extend(ascii_to_amiga_events(scripted_cmd))
                    cmd_done_poll = polls + 80
                while m_idx < len(m_steps) and not pending_recs and polls >= m_wait_until_poll:
                    st = m_steps[m_idx]
                    op, _, arg = st.partition(":")
                    if op == "wf":
                        if frames < int(arg):
                            break
                        m_idx += 1
                    elif op == "wp":
                        m_wait_until_poll = polls + int(arg)
                        m_idx += 1
                        break
                    elif op == "click":
                        x, y = [int(v) for v in arg.split(",")]
                        print(f"  [SCRIPT poll={polls}] click {x},{y}")
                        pending_recs.extend([("M", 0xC0, x, y), ("M", 0x40, x, y), ("M", 0xC0, x, y)])
                        m_idx += 1
                    elif op == "dbl":
                        x, y = [int(v) for v in arg.split(",")]
                        print(f"  [SCRIPT poll={polls}] dbl {x},{y}")
                        pending_recs.extend([("M", 0xC0, x, y), ("M", 0x40, x, y), ("M", 0xC0, x, y),
                                             ("M", 0x40, x, y), ("M", 0xC0, x, y)])
                        m_idx += 1
                    elif op == "drag":
                        x1, y1, x2, y2 = [int(v) for v in arg.split(",")]
                        print(f"  [SCRIPT poll={polls}] drag {x1},{y1} -> {x2},{y2}")
                        pending_recs.extend([("M", 0xC0, x1, y1), ("M", 0x40, x1, y1)])
                        for si in range(1, 7):
                            pending_recs.append(("M", 0x40, x1 + (x2 - x1) * si // 6, y1 + (y2 - y1) * si // 6))
                        pending_recs.append(("M", 0xC0, x2, y2))
                        m_idx += 1
                    elif op == "quit":
                        print(f"  [SCRIPT poll={polls}] quit")
                        pending_recs.append(("R", 0, 0, 0))
                        m_idx += 1
                    else:
                        m_idx += 1
                if stop_evt.is_set() or (cmd_done_poll is not None and polls >= cmd_done_poll):
                    pending_recs.append(("R", 0, 0, 0))
                batch = pending_recs[:16]
                del pending_recs[:16]
                if any(len(r) == 4 and r[0] == "M" and r[1] != 0xC0 for r in batch):
                    print(f"  [M2IR poll={polls}] {batch}")
                out = bytearray(b"M2IR" + bytes([len(batch)]))
                for rec in batch:
                    if len(rec) == 2:
                        t_ch, code = rec
                        out.extend(bytes([ord(t_ch), code & 0x7F, 0, 0, 0, 0]))
                    else:
                        t_ch, btn, x, y = rec
                        if t_ch == "R":
                            out.extend(b"R\x00\x00\x00\x00\x00")
                        else:
                            out.extend(struct.pack(">BBHH", ord(t_ch), btn, x, y))
                s.sendall(bytes(out))
            elif tag == b"M2DN":
                code = struct.unpack(">I", m1.recv_exact(s, 4, timeout=10.0))[0]
                rep = m1.recv_exact(s, 6, timeout=10.0)
                print(f"Clean exit! M2DN={code:#x} m1_rep={rep!r} sectors={sectors} frames={frames} polls={polls}")
                break
            else:
                print(f"Unexpected tag from device: {tag!r}")
                break

        tail = m1.cmd_quit(s)
        print(f"QUIT OK -> {tail.replace(chr(13)+chr(10), ' | ')}")
    finally:
        try:
            s.close()
        except Exception:
            pass


def run_x11(scripted_cmd=None, mode: int = 1, df1_path=None, mouse_script=None, record_path=None,
            host: str = None, adf_path: str = None):
    import tkinter as tk
    from PIL import ImageTk

    ev_q = queue.Queue()
    stop_evt = threading.Event()
    latest = [None]
    cursor = [0, 0, 0xC0]  # bit7=LMB up, bit6=RMB up
    dirty = [False]
    rec_proc = [None]
    rec_frame = [blank_bytes := Image.new("RGB", (WIN_W, WIN_H), PAL_WB13[0]).tobytes()]
    rec_frames = [0]
    rec_t0 = [None]
    if record_path:
        rec_proc[0] = subprocess.Popen(
            [
                "ffmpeg", "-y", "-loglevel", "warning",
                "-f", "rawvideo", "-pix_fmt", "rgb24",
                "-s", f"{WIN_W}x{WIN_H}", "-r", "25", "-i", "-",
                "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                str(record_path),
            ],
            stdin=subprocess.PIPE,
        )
        rec_t0[0] = time.monotonic()
        print(f"Recording live window -> {record_path} ({WIN_W}x{WIN_H} @ 25 fps)")

    def on_frame(img):
        latest[0] = img
        dirty[0] = True

    root = tk.Tk()
    root.title("HP JetDirect 500X — Amiga Kickstart 1.3 (640x400)")
    blank = Image.new("RGB", (WIN_W, WIN_H), PAL_WB13[0])
    photo_ref = [ImageTk.PhotoImage(blank)]
    label = tk.Label(root, image=photo_ref[0], bg="black", cursor="left_ptr")
    label.pack()
    status = tk.Label(root, text="Booting Kickstart 1.3...", anchor="w")
    status.pack(fill="x")

    def map_xy(ev):
        sw = latest[0].width if latest[0] is not None else 640
        sh = latest[0].height if latest[0] is not None else 200
        x = max(0, min(sw - 1, ev.x * sw // WIN_W))
        y = max(0, min(sh - 1, ev.y * sh // WIN_H))
        return x, y

    def on_key(ev, is_up):
        ks = ev.keysym
        if ks == "Escape" and not is_up:
            stop_evt.set()
            return
        if ks in X11_TO_AMIGA:
            ev_q.put(("k" if is_up else "K", X11_TO_AMIGA[ks]))
        elif ks.lower() in X11_TO_AMIGA:
            ev_q.put(("k" if is_up else "K", X11_TO_AMIGA[ks.lower()]))

    def on_motion(ev):
        x, y = map_xy(ev)
        if x == cursor[0] and y == cursor[1]:
            return
        cursor[0], cursor[1] = x, y
        if ev_q.qsize() < 4:
            ev_q.put(("M", cursor[2], x, y))
        dirty[0] = True

    def on_btn(ev, mask, down):
        x, y = map_xy(ev)
        cursor[0], cursor[1] = x, y
        if down:
            cursor[2] &= ~mask
        else:
            cursor[2] |= mask
        ev_q.put(("M", cursor[2], x, y))
        dirty[0] = True

    root.bind("<KeyPress>", lambda e: on_key(e, False))
    root.bind("<KeyRelease>", lambda e: on_key(e, True))
    label.bind("<Motion>", on_motion)
    label.bind("<ButtonPress-1>", lambda e: on_btn(e, 0x80, True))
    label.bind("<ButtonRelease-1>", lambda e: on_btn(e, 0x80, False))
    label.bind("<ButtonPress-3>", lambda e: on_btn(e, 0x40, True))
    label.bind("<ButtonRelease-3>", lambda e: on_btn(e, 0x40, False))
    root.protocol("WM_DELETE_WINDOW", lambda: stop_evt.set())

    def worker():
        try:
            run_rpc_session(ev_q, on_frame, stop_evt, scripted_cmd=scripted_cmd, mode=mode,
                            df1_path=df1_path, mouse_script=mouse_script, host=host, adf_path=adf_path)
        except Exception as e:
            print(f"Session error: {e}")
        finally:
            stop_evt.set()

    th = threading.Thread(target=worker, daemon=True)
    th.start()

    def refresh():
        if dirty[0] and latest[0] is not None:
            dirty[0] = False
            im = latest[0].copy()
            # Draw crisp Amiga-style arrow cursor overlay
            cx, cy = cursor[0], cursor[1]
            dr = ImageDraw.Draw(im)
            poly = [(cx, cy), (cx, cy + 10), (cx + 3, cy + 7), (cx + 6, cy + 12),
                    (cx + 8, cy + 11), (cx + 5, cy + 6), (cx + 9, cy + 6)]
            dr.polygon(poly, fill=(255, 136, 0), outline=(0, 0, 0))
            scaled = im.resize((WIN_W, WIN_H), Image.Resampling.NEAREST)
            rec_frame[0] = scaled.tobytes()
            photo_ref[0] = ImageTk.PhotoImage(scaled)
            label.configure(image=photo_ref[0])
            rec_tag = f" | REC {rec_frames[0]/25:.1f}s" if rec_proc[0] is not None else ""
            status.configure(text=f"LIVE on J3265A | {im.width}x{im.height} -> {WIN_W}x{WIN_H} | mouse=({cx},{cy}){rec_tag} | Esc to exit")
        if rec_proc[0] is not None and rec_proc[0].stdin is not None:
            try:
                target = int((time.monotonic() - rec_t0[0]) * 25.0)
                n_emit = max(1, min(10, target - rec_frames[0]))
                for _ in range(n_emit):
                    rec_proc[0].stdin.write(rec_frame[0])
                    rec_frames[0] += 1
            except BrokenPipeError:
                rec_proc[0] = None
        if not th.is_alive():
            root.destroy()
            return
        root.after(40, refresh)

    root.after(40, refresh)
    try:
        root.mainloop()
    finally:
        stop_evt.set()
        th.join(timeout=5.0)
        if rec_proc[0] is not None:
            try:
                if rec_proc[0].stdin is not None:
                    rec_proc[0].stdin.close()
                rec_proc[0].wait(timeout=15.0)
                print(f"Saved video -> {record_path} ({rec_frames[0]} frames, {rec_frames[0]/25:.1f}s)")
            except Exception as e:
                print(f"Video finalize error: {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", type=str, default=m1.DEFAULT_HOST, help="JetDirect IP or hostname (default: %(default)s)")
    ap.add_argument("--adf", type=str, default=str(ADF_PATH), help="Path to Workbench 1.3.2 ADF for DF0: (default: %(default)s)")
    ap.add_argument("--no-x11", action="store_true", help="Headless mode (save build/m4_live.png)")
    ap.add_argument("--cmd", type=str, default=None, help="Type scripted command into AmigaDOS Shell")
    ap.add_argument("--mode", type=int, default=3, help="1=AmigaDOS Shell, 2=Workbench 1.3.2, 3=Insert Disk -> Workbench")
    ap.add_argument("--df1", type=str, default=None, help="Optional second ADF image for DF1:")
    ap.add_argument("--mouse-script", type=str, default=None, help="Scripted mouse steps (wf:N;wp:N;click:x,y;dbl:x,y;drag:x1,y1,x2,y2;quit)")
    ap.add_argument("--record", type=str, default=None, help="Record live 640x400 display (with cursor) to MP4 via ffmpeg")
    args = ap.parse_args()

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    if args.no_x11 or not os.environ.get("DISPLAY"):
        run_rpc_session(queue.Queue(), None, threading.Event(), scripted_cmd=args.cmd, mode=args.mode,
                        df1_path=args.df1, mouse_script=args.mouse_script, host=args.host, adf_path=args.adf)
    else:
        run_x11(scripted_cmd=args.cmd, mode=args.mode, df1_path=args.df1, mouse_script=args.mouse_script,
                record_path=args.record, host=args.host, adf_path=args.adf)


if __name__ == "__main__":
    main()
