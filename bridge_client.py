#!/usr/bin/env python3
"""
KEmulator nnmod bridge client - Windows native (no WSL, no POSIX FIFO).

The upstream bridge frontend uses 4 POSIX FIFOs + a shared mmap file, which
doesn't work on Windows. This fork replaces the 4 FIFOs with 4 loopback TCP
channels while keeping the exact same on-wire protocol and the mmap screen
file. Works on Windows, Linux and macOS.

Protocol reference: BridgeFrontendDocs.md in shinovon/KEmulator.

Architecture (client side):
  CH 'I'  client -> emu   ASCII command lines ("K D -6\\n" etc)
  CH 'S'  emu    -> client binary packets: 1 byte type + 4 byte BE length + payload
  CH 'R'  emu    -> client one byte 0x0A when a frame is ready
  CH 'D'  client -> emu   one byte 0x0A after the frame is consumed
  screen  mmap file, W*H*4 bytes RGBA8888, written by emu, read by client

Usage:
  python3 bridge_client.py game.jar --emu-jar KEmulator-bridge.jar \
      --java "C:\\Program Files\\Java\\jre1.8.0_351\\bin\\java.exe" \
      --snapshot frame.png
"""

import argparse
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

CH_INPUT = b'I'
CH_STATE = b'S'
CH_READY = b'R'
CH_READ = b'D'


# ---- input event builders (unchanged protocol) ----
def key(state: str, code: int) -> bytes:
    """state: D=down, R=repeat, U=up. code: J2ME keycode (-6 = left softkey)."""
    return f"K {state} {code}\n".encode("ascii")


def tap(pointer: int, state: str, x: int, y: int) -> bytes:
    """state: D=down, M=move, U=up."""
    return f"T {pointer} {state} {x} {y}\n".encode("ascii")


def command(cmd_id: int) -> bytes:
    return f"C {cmd_id}\n".encode("ascii")


def permission(perm_id: int, granted: bool = True) -> bytes:
    return f"P {perm_id} {1 if granted else 0}\n".encode("ascii")


def xray(enabled: bool) -> bytes:
    return f"X {1 if enabled else 0}\n".encode("ascii")


class BridgeClient:
    def __init__(self, jar: str, java: str = "java",
                 emu_jar: str = "KEmulator-bridge.jar",
                 width: int = 240, height: int = 320,
                 workdir: str = ".", port: int = 28731,
                 bridge_dir: str | None = None):
        self.jar = Path(jar).resolve()
        self.java = java
        self.emu_jar = Path(emu_jar).resolve()
        self.w, self.h = width, height
        self.workdir = Path(workdir).resolve()
        self.port = port
        self.d = Path(bridge_dir).resolve() if bridge_dir else (Path(tempfile.gettempdir()) / "kem")
        self.proc = None
        self._frames = 0
        self._running = True
        self._socks = []
        self._screen = None
        self._pkt_lock = threading.Lock()
        self._packets = []

    def _connect_channel(self, ident: bytes, timeout: float = 15.0) -> socket.socket:
        """Connect to the emulator's TCP listener and announce the channel id."""
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            try:
                s = socket.create_connection(("127.0.0.1", self.port), timeout=2)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.sendall(ident)
                self._socks.append(s)
                return s
            except OSError as e:
                last = e
                time.sleep(0.2)
        raise RuntimeError(f"cannot connect to bridge port {self.port}: {last}")

    @staticmethod
    def _recv_exact(s: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = s.recv(n - len(buf))
            if not chunk:
                raise EOFError("socket closed")
            buf.extend(chunk)
        return bytes(buf)

    def start(self):
        self.d.mkdir(parents=True, exist_ok=True)
        screen = self.d / "screen"
        # Pre-allocate framebuffer file; the emulator maps it read-write.
        with open(screen, "wb") as f:
            f.truncate(4 * self.w * self.h)

        libs = [p for p in self.workdir.glob("*.jar")]
        cp = os.pathsep.join([str(self.emu_jar)] + [str(p) for p in libs])
        cmd = [self.java,
               f"-Dkem.bridge.port={self.port}",
               f"-Dkem.bridge.dir={self.d}",
               "-cp", cp,
               "emulator.Emulator",
               "-bridge", "-jar", str(self.jar)]
        # -size must be given as JVM args consumed by parseLaunchArgs; note the
        # upstream frontend is constructed before parseLaunchArgs, so width/height
        # here mainly inform our own framebuffer size. Keep them for the client.
        print(f"[bridge] launching: {' '.join(cmd)}", file=sys.stderr)
        self.proc = subprocess.Popen(cmd, cwd=str(self.workdir),
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

        # Connect in the same order the emulator accepts (I, S, R, D).
        self.fin = self._connect_channel(CH_INPUT)
        self.state = self._connect_channel(CH_STATE)
        self.ready = self._connect_channel(CH_READY)
        self.reader = self._connect_channel(CH_READ)
        self._screen = open(screen, "r+b", buffering=0)

        threading.Thread(target=self._pump_output, daemon=True).start()
        threading.Thread(target=self._pump_state, daemon=True).start()
        threading.Thread(target=self._pump_frames, daemon=True).start()
        print("[bridge] ready", file=sys.stderr)

    def _pump_output(self):
        for line in self.proc.stdout:
            print(f"[emu] {line.decode('utf-8', 'replace').rstrip()}", file=sys.stderr)

    def _pump_state(self):
        """Continuously decode state packets into a queue for get_packets()."""
        while self._running:
            try:
                t = self.state.recv(1)
                if not t:
                    break
                raw_len = self._recv_exact(self.state, 4)
                n = struct.unpack(">I", raw_len)[0]
                payload = self._recv_exact(self.state, n) if n else b""
                with self._pkt_lock:
                    self._packets.append((t.decode("latin1"), payload))
            except (OSError, EOFError) as e:
                if self._running:
                    print(f"[bridge] state pump stopped: {e}", file=sys.stderr)
                break

    def _pump_frames(self):
        """Consume ready notifications and hand the buffer back to KEmulator."""
        while self._running:
            try:
                b = self.ready.recv(1)
                if not b:
                    break
                self._frames += 1
                self.reader.sendall(b"\x0a")
            except OSError as e:
                if self._running:
                    print(f"[bridge] frame pump stopped: {e}", file=sys.stderr)
                break

    def send(self, data: bytes):
        self.fin.sendall(data)

    def get_packets(self):
        """Drain and return all queued state packets [(type_char, payload_bytes)]."""
        with self._pkt_lock:
            out = list(self._packets)
            self._packets.clear()
        return out

    def grab_frame(self, out_path: str | None = None) -> bytes:
        """Read the RGBA8888 framebuffer. Needs PIL only to save PNG."""
        self._screen.seek(0)
        raw = self._screen.read(4 * self.w * self.h)
        if out_path and len(raw) == 4 * self.w * self.h:
            try:
                from PIL import Image
                Image.frombytes("RGBA", (self.w, self.h), raw).save(out_path)
            except ImportError:
                print("[bridge] PIL not installed, raw frame only", file=sys.stderr)
        return raw

    @property
    def frames(self) -> int:
        return self._frames

    def stop(self):
        self._running = False
        for s in self._socks:
            try:
                s.close()
            except OSError:
                pass
        try:
            self._screen.close()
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
    ap.add_argument("--port", type=int, default=28731)
    ap.add_argument("--bridge-dir", default=None)
    ap.add_argument("--snapshot", help="save first frame to this PNG path")
    args = ap.parse_args()

    c = BridgeClient(args.jar, java=args.java, emu_jar=args.emu_jar,
                     width=args.width, height=args.height, workdir=args.workdir,
                     port=args.port, bridge_dir=args.bridge_dir)
    c.start()
    try:
        time.sleep(4)  # let MIDlet boot
        print(f"[bridge] frames seen: {c.frames}", file=sys.stderr)
        print(f"[bridge] packets: {[t for t, _ in c.get_packets()]}", file=sys.stderr)
        if args.snapshot:
            c.grab_frame(args.snapshot)
            print(f"[bridge] saved {args.snapshot}", file=sys.stderr)
        # Demo: press and release left softkey
        c.send(key("D", -6))
        time.sleep(0.1)
        c.send(key("U", -6))
        time.sleep(2)
        print(f"[bridge] frames after key: {c.frames}", file=sys.stderr)
    finally:
        c.stop()


if __name__ == "__main__":
    main()
