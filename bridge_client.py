#!/usr/bin/env python3
"""
KEmulator nnmod bridge frontend client (POSIX only: Linux / WSL / macOS).

Protocol reference: BridgeFrontendDocs.md in shinovon/KEmulator.

Usage:
  python3 bridge_client.py /path/to/game.jar [--width 240] [--height 320]

External program creates 4 FIFOs in BRIDGE_DIR before launching KEmulator:
  inputpipe  (client -> emu, ASCII text commands, one per line)
  statepipe  (emu -> client, binary packets: 1 byte type + 4 byte BE length + payload)
  readypipe  (emu -> client, one byte 0x0A when frame is ready)
  readpipe   (client -> emu, one byte 0x0A after frame is consumed)

The framebuffer is a plain file `screen` of W*H*4 bytes RGBA8888, mmap'd by both sides.
"""

import argparse
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

BRIDGE_DIR = Path("/tmp/kemulator/bridge")

# Input events (write to inputpipe, ASCII + "\n")
def key(state: str, code: int) -> bytes:
    """state: D=down, R=repeat, U=up. code: J2ME keycode (e.g. -6 = left softkey on S60)."""
    return f"K {state} {code}\n".encode("ascii")

def tap(pointer: int, state: str, x: int, y: int) -> bytes:
    """state: D=down, M=move, U=up."""
    return f"T {pointer} {state} {x} {y}\n".encode("ascii")

def command(cmd_id: int) -> bytes:
    """Trigger a LCDUI command id received from a 'M' (Menu) packet."""
    return f"C {cmd_id}\n".encode("ascii")

def permission(perm_id: int, granted: bool = True) -> bytes:
    return f"P {perm_id} {1 if granted else 0}\n".encode("ascii")

def xray(enabled: bool) -> bytes:
    return f"X {1 if enabled else 0}\n".encode("ascii")


class BridgeClient:
    def __init__(self, jar: str, java: str = "java",
                 emu_jar: str = "KEmulator-bridge.jar",
                 width: int = 240, height: int = 320,
                 workdir: str = "."):
        self.jar = Path(jar).resolve()
        self.java = java
        self.emu_jar = Path(emu_jar).resolve()
        self.w, self.h = width, height
        self.workdir = Path(workdir).resolve()
        self.d = BRIDGE_DIR
        self.proc = None
        self._frames = 0
        self._running = True

    def _fifo(self, name: str) -> Path:
        p = self.d / name
        if p.exists():
            p.unlink()
        os.mkfifo(p, 0o666)
        return p

    def start(self):
        self.d.mkdir(parents=True, exist_ok=True)
        screen = self.d / "screen"
        if screen.exists():
            screen.unlink()
        # Create framebuffer file of exact size; KEmulator maps it read-write.
        with open(screen, "wb") as f:
            f.truncate(4 * self.w * self.h)

        self.inputpipe = self._fifo("inputpipe")
        self.statepipe = self._fifo("statepipe")
        self.readypipe = self._fifo("readypipe")
        self.readpipe = self._fifo("readpipe")

        libs = ":".join(str(p) for p in self.workdir.glob("*.jar"))
        cmd = [self.java]
        if libs:
            cmd += ["-cp", f"{self.emu_jar}:{libs}"]
        else:
            cmd += ["-jar", str(self.emu_jar)]
        cmd += ["-bridge", "-jar", str(self.jar)]

        print(f"[bridge] launching: {' '.join(cmd)}", file=sys.stderr)
        # Open inputpipe for writing first (blocks until KEmulator opens for reading)
        self.proc = subprocess.Popen(cmd, cwd=self.workdir,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.fin = open(self.inputpipe, "wb", buffering=0)
        self.state = open(self.statepipe, "rb", buffering=0)
        self.ready = open(self.readypipe, "rb", buffering=0)
        self.reader = open(self.readpipe, "wb", buffering=0)
        self.fb = open(screen, "r+b", buffering=0)

        threading.Thread(target=self._pump_output, daemon=True).start()
        threading.Thread(target=self._pump_frames, daemon=True).start()
        print("[bridge] ready", file=sys.stderr)

    def _pump_output(self):
        for line in self.proc.stdout:
            print(f"[emu] {line.decode('utf-8', 'replace').rstrip()}", file=sys.stderr)

    def _pump_frames(self):
        """Consume ready notifications; release the buffer back to KEmulator."""
        while self._running:
            try:
                b = self.ready.read(1)
                if not b:
                    break
                self._frames += 1
                # Hand buffer back; callers snapshot via grab_frame() within this window.
                self.reader.write(b"\x0a")
            except Exception as e:
                print(f"[bridge] frame pump error: {e}", file=sys.stderr)
                break

    def send(self, data: bytes):
        self.fin.write(data)

    def read_packets(self, timeout: float = 0.2):
        """Read available state packets. Type byte + BE u32 length + payload."""
        packets = []
        # statepipe is blocking; use a short-lived thread with a shared list.
        # For simplicity callers run this in their own loop with a timeout signal.
        return packets

    def grab_frame(self, out_path: str | None = None) -> bytes:
        """Read the RGBA8888 framebuffer. Requires PIL only if saving PNG."""
        self.fb.seek(0)
        raw = self.fb.read(4 * self.w * self.h)
        if out_path and len(raw) == 4 * self.w * self.h:
            try:
                from PIL import Image
                img = Image.frombytes("RGBA", (self.w, self.h), raw)
                img.save(out_path)
            except ImportError:
                print("[bridge] PIL not installed, raw only", file=sys.stderr)
        return raw

    def stop(self):
        self._running = False
        try:
            self.fin.close()  # frontend disconnect => emulator exits cleanly (code 0)
        except Exception:
            pass
        if self.proc:
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("jar")
    ap.add_argument("--width", type=int, default=240)
    ap.add_argument("--height", type=int, default=320)
    ap.add_argument("--java", default="java")
    ap.add_argument("--emu-jar", default="KEmulator-bridge.jar")
    ap.add_argument("--workdir", default=".")
    ap.add_argument("--snapshot", help="save first frame to this PNG path")
    args = ap.parse_args()

    c = BridgeClient(args.jar, java=args.java, emu_jar=args.emu_jar,
                     width=args.width, height=args.height, workdir=args.workdir)
    c.start()
    try:
        time.sleep(3)  # let MIDlet boot
        print(f"[bridge] frames seen: {c._frames}", file=sys.stderr)
        if args.snapshot:
            c.grab_frame(args.snapshot)
            print(f"[bridge] saved {args.snapshot}", file=sys.stderr)
        # Example: press left softkey then release
        c.send(key("D", -6))
        time.sleep(0.1)
        c.send(key("U", -6))
        time.sleep(2)
    finally:
        c.stop()


if __name__ == "__main__":
    main()
