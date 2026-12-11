#!/usr/bin/env python3
"""
KEmulator nnmod bridge client - Windows native (no WSL, no POSIX FIFO).

Upstream bridge uses 4 POSIX FIFOs + a shared mmap file (Windows cannot create
FIFOs). Our fork replaces the 4 FIFOs with 4 loopback TCP channels, keeping the
exact on-wire protocol and the mmap screen file. Works on Windows/Linux/macOS.

Protocol:
  CH 'I'  client -> emu   ASCII command lines ("K D -6\\n" etc)
  CH 'S'  emu    -> client binary: 1 byte type + 4 byte BE length + payload
  CH 'R'  emu    -> client 0x0A when a frame is ready
  CH 'D'  client -> emu   0x0A after the frame has been consumed
  screen  mmap file, W*H*4 bytes RGBA8888, written by emu, read by client
  screen.meta (optional, written by emu) authoritative width/height/bpp/frame

Frame ownership (important for deterministic capture):
  emu writes framebuffer -> sends 'R' -> blocks on 'D' -> writes next frame.
  Therefore the client MUST read the framebuffer BEFORE sending the 'D' pulse.
  - Default (manual_frames=False): a pump thread auto-consumes each frame so the
    emulator never stalls (simple "live view" behaviour).
  - Deterministic mode (manual_frames=True): call read_frame()/wait_frames(n);
    only those calls send 'D'. Guarantees you read a complete, stable frame.

Usage:
  python3 bridge_client.py game.jar --snapshot frame.png
  python3 bridge_client.py game.jar --rms <savedir> --wait-frames 120 --snapshot f.png
"""

import argparse
import os
import queue
import re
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


# ---- input event builders (protocol unchanged) ----
def key(state: str, code: int) -> bytes:
    """state: D=down, R=repeat, U=up. code: J2ME keycode (-6 = left softkey)."""
    return f"K {state} {code}\n".encode("ascii")


def tap(pointer: int, state: str, x: int, y: int) -> bytes:
    return f"T {pointer} {state} {x} {y}\n".encode("ascii")


# Named keys -> J2ME keycodes. EventQueue.processInputEvent feeds the value
# straight into Canvas._invokeKeyPressed(), so it must be a J2ME keycode
# (Canvas.UP=-1 ... FIRE=-5), not a KEmulator device-key index.
# This title is softkey-driven: lsk/rsk navigate, FIRE does nothing.
KEY_NAMES = {
    "lsk": -6, "soft1": -6, "softleft": -6, "menu": -6, "s1": -6,
    "rsk": -7, "soft2": -7, "softright": -7, "s2": -7,
    "up": -1, "down": -2, "left": -3, "right": -4,
    "fire": -5, "ok": -5, "select": -5, "center": -5, "middle": -5,
    "*": 42, "#": 35,
}
for _d in "0123456789":
    KEY_NAMES[_d] = ord(_d)


def parse_key_names(spec: str) -> int:
    """'lsk' -> -6 (J2ME keycode), '5' -> 53, '-6' -> -6."""
    key = spec.strip().lower()
    if key in KEY_NAMES:
        return KEY_NAMES[key]
    return int(key)


def command(cmd_id: int) -> bytes:
    return f"C {cmd_id}\n".encode("ascii")


def permission(perm_id: int, granted: bool = True) -> bytes:
    return f"P {perm_id} {1 if granted else 0}\n".encode("ascii")


def xray(enabled: bool) -> bytes:
    return f"X {1 if enabled else 0}\n".encode("ascii")


class BridgeError(RuntimeError):
    pass


class BridgeClient:
    def __init__(self, jar: str, java: str = "java",
                 emu_jar: str = "KEmulator-bridge.jar",
                 width: int = 240, height: int = 320,
                 workdir: str | None = None, port: int = 28731,
                 bridge_dir: str | None = None,
                 rms_dir: str | None = None,
                 jad: str | None = None,
                 device: str | None = None,
                 manual_frames: bool = False,
                 connect_timeout: float = 20.0,
                 log_file: str | None = None,
                 font: str = "Microsoft YaHei",
                 mono_font: str = "Consolas",
                 encoding: str = "GBK",
                 fps: int = 60, trace: str = ""):
        self.jar = Path(jar).resolve()
        self.java = java
        self.emu_jar = Path(emu_jar).resolve()
        self.w, self.h = width, height
        self.workdir = Path(workdir).resolve() if workdir else Path(__file__).resolve().parent
        self.port = port
        self.rms_dir = Path(rms_dir).resolve() if rms_dir else None
        self.jad = Path(jad).resolve() if jad else None
        self.device = device
        self.manual_frames = manual_frames
        self.connect_timeout = connect_timeout
        self.log_file = Path(log_file).resolve() if log_file else None
        self.font = font
        self.mono_font = mono_font
        self.encoding = encoding
        self.fps = fps
        self.trace = trace
        # Bridge scratch dir (screen mmap, probe replies). Keep it next to the
        # workdir instead of %TEMP%: everything this tool creates stays inside
        # the project, and the probe reply file is easy to find.
        self.d = (Path(bridge_dir).resolve() if bridge_dir
                  else (self.workdir / ".bridge"))
        self.d.mkdir(parents=True, exist_ok=True)

        self.proc = None
        self._frames = 0            # number of 'ready' pulses received
        self._consumed = 0          # number of 'D' pulses sent
        self._running = True
        self._socks = []
        self._screen = None
        self._pkt_lock = threading.Lock()
        self._packets = []
        self._probe_seq = 0
        self._ready_q = queue.Queue()
        self._log_tail = []
        self._log_lock = threading.Lock()
        self._resolved_w = None
        self._resolved_h = None
        # dev config path where property.txt lives (portable mode = jar dir)
        self._property_path = self.workdir / "property.txt"

    # ---------- logging ----------
    def _log(self, msg: str):
        with self._log_lock:
            self._log_tail.append(msg.rstrip())
            if len(self._log_tail) > 200:
                self._log_tail.pop(0)
        print(f"[emu] {msg.rstrip()}", file=sys.stderr)

    def emulator_log(self, n: int = 20) -> str:
        with self._log_lock:
            return "\n".join(self._log_tail[-n:])

    # ---------- setup ----------
    @staticmethod
    def _prop_unescape(s: str) -> str:
        out = []
        i = 0
        while i < len(s):
            c = s[i]
            if c == "\\" and i + 1 < len(s):
                n = s[i + 1]
                out.append({"t": "\t", "n": "\n", "r": "\r", "f": "\f"}.get(n, n))
                i += 2
            else:
                out.append(c)
                i += 1
        return "".join(out)

    @staticmethod
    def _prop_escape(s: str) -> str:
        # property.txt is a java.util.Properties file: backslash starts an escape
        # sequence, so "E:\test\..." is read back as "E:<TAB>est...". Windows paths
        # must be written with doubled separators or the emulator looks for a
        # directory that does not exist and RecordStore.openRecordStore() throws.
        return (s.replace("\\", "\\\\")
                 .replace("\t", "\\t")
                 .replace("\n", "\\n")
                 .replace("\r", "\\r"))

    def _write_property(self):
        """Write property.txt so the emulator picks device / FPS / RMS folder."""
        lines = {}
        if self._property_path.exists():
            for ln in self._property_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if "=" in ln:
                    k, v = ln.split("=", 1)
                    lines[k.strip()] = self._prop_unescape(v.strip())
        # Frame rate: 30 for reproducible captures, 60 (default) smoother to play, 0/120 = unlimited.
        lines["FrameRate"] = str(self.fps)
        # Without DefaultFont the emulator asks SWT's Display for the system font,
        # which does not exist in bridge mode (NPE) and, on a non-Chinese locale,
        # falls back to a font with no CJK glyphs - every Chinese glyph renders as
        # a box. Pin an explicit family so the output does not depend on locale.
        if self.font:
            lines["DefaultFont"] = self.font
        if self.mono_font:
            lines["MonospacedFont"] = self.mono_font
        if self.device:
            # Property/AppSettings read "DevicePreset"; "Device" is silently ignored.
            lines["DevicePreset"] = self.device
        if self.rms_dir:
            self.rms_dir.mkdir(parents=True, exist_ok=True)
            lines["RMSFolder"] = str(self.rms_dir)
        try:
            self._property_path.write_text(
                "\n".join(f"{k}={self._prop_escape(str(v))}" for k, v in lines.items()) + "\n",
                encoding="utf-8")
            self._log(f"[bridge] wrote {self._property_path}")
        except OSError as e:
            self._log(f"[bridge] WARN cannot write property.txt: {e}")

    def _read_meta(self):
        """Prefer authoritative screen.meta written by the emulator."""
        meta = self.d / "screen.meta"
        if meta.exists():
            try:
                for ln in meta.read_text(encoding="utf-8").splitlines():
                    if "=" not in ln:
                        continue
                    k, v = ln.split("=", 1)
                    k, v = k.strip().lower(), v.strip()
                    if k == "width":
                        self._resolved_w = int(v)
                    elif k == "height":
                        self._resolved_h = int(v)
            except (OSError, ValueError):
                pass
        if self._resolved_w and self._resolved_h:
            self.w, self.h = self._resolved_w, self._resolved_h

    def _connect_channel(self, ident: bytes, timeout: float | None = None) -> socket.socket:
        timeout = timeout if timeout is not None else self.connect_timeout
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            # Fail fast if the emulator process already died - but read its last
            # words first, otherwise the diagnosis is an empty log.
            if self.proc is not None and self.proc.poll() is not None:
                self._drain_output()
                raise BridgeError(
                    "emulator exited before bridge was ready (code %s).\n"
                    "--- emulator log (last 20 lines) ---\n%s"
                    % (self.proc.returncode, self.emulator_log(20)))
            try:
                s = socket.create_connection(("127.0.0.1", self.port), timeout=2)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                s.sendall(ident)
                self._socks.append(s)
                return s
            except OSError as e:
                last = e
                time.sleep(0.2)
        raise BridgeError(
            "cannot connect to bridge port %d: %s\n"
            "--- emulator log (last 20 lines) ---\n%s"
            % (self.port, last, self.emulator_log(20)))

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
        # P6: fail fast with a clear message if the port is already bound.
        probe = socket.socket()
        try:
            probe.bind(("127.0.0.1", self.port))
        except OSError as e:
            raise BridgeError(f"bridge port {self.port} is unavailable: {e}. Use --port <other>.")
        finally:
            probe.close()

        self.d.mkdir(parents=True, exist_ok=True)
        self._write_property()

        screen = self.d / "screen"
        with open(screen, "wb") as f:
            f.truncate(4 * self.w * self.h)

        libs = [p for p in self.workdir.glob("*.jar") if p.resolve() != self.emu_jar]
        cp = os.pathsep.join([str(self.emu_jar)] + [str(p) for p in libs])
        cmd = [self.java,
               f"-Dkem.bridge.port={self.port}",
               f"-Dkem.bridge.dir={self.d}"]
        # file.encoding is the charset used by new String(byte[]) inside the MIDlet.
        # These JARs are GBK-era Chinese builds: on a ja-JP/other locale the JVM
        # defaults to a different charset, every caption decodes to mojibake and the
        # missing glyphs show up as boxes. It must be set at launch - it is read-only
        # once the VM is up.
        if self.encoding:
            cmd.append(f"-Dfile.encoding={self.encoding}")
        if self.rms_dir:
            cmd.append(f"-Dkem.bridge.rms={self.rms_dir}")
        if self.trace:
            # Optional ASM method tracing, e.g. "p#c,ab" - see MethodTrace.
            cmd.append(f"-Dkem.bridge.trace={self.trace}")
        cmd += ["-cp", cp, "emulator.Emulator", "-bridge"]
        # The framebuffer is mapped from the geometry we told the emulator, and
        # -screen is what actually sets it (the emulator pre-scans it in bridge
        # mode). Never rely on its 240x320 default.
        cmd += ["-screen", f"{self.w}x{self.h}"]
        if self.device:
            cmd += ["-device", self.device]
        if self.jad:
            cmd += ["-jad", str(self.jad)]
        cmd += ["-jar", str(self.jar)]

        self._log(f"launching: {' '.join(cmd)}")
        # A plain file is far more reliable than a pipe when the emulator dies or
        # stalls: nothing is lost, and it can be tailed while the run is alive.
        self._logfh = open(self.log_file, "wb") if self.log_file else None
        self.proc = subprocess.Popen(cmd, cwd=str(self.workdir),
                                     stdout=self._logfh if self._logfh else subprocess.PIPE,
                                     stderr=subprocess.STDOUT)

        self.fin = self._connect_channel(CH_INPUT)
        self.state = self._connect_channel(CH_STATE)
        self.ready = self._connect_channel(CH_READY)
        self.reader = self._connect_channel(CH_READ)
        self._out_thread = threading.Thread(target=self._pump_output, daemon=True)
        self._out_thread.start()
        threading.Thread(target=self._pump_state, daemon=True).start()
        threading.Thread(target=self._pump_frames, daemon=True).start()

        # meta may be written slightly after listen; give it a moment.
        time.sleep(0.2)
        self._read_meta()
        self._screen = open(screen, "r+b", buffering=0)
        self._log(f"ready {self.w}x{self.h}"
                  + (" (from screen.meta)" if self._resolved_w else ""))

    # ---------- pumps ----------
    def _pump_output(self):
        if self.proc.stdout is None:
            return
        for line in self.proc.stdout:
            self._log(line.decode("utf-8", "replace"))

    def _drain_output(self, timeout: float = 1.5):
        """Give the log pump a moment to finish after the process died.

        Without this the failure message is built from a half-empty log buffer:
        the process exits, poll() trips immediately, and whatever it printed on
        the way out is still sitting in the pipe.
        """
        t = getattr(self, "_out_thread", None)
        if t is not None:
            t.join(timeout)

    def _pump_state(self):
        while self._running:
            try:
                t = self.state.recv(1)
                if not t:
                    break
                n = struct.unpack(">I", self._recv_exact(self.state, 4))[0]
                payload = self._recv_exact(self.state, n) if n else b""
                with self._pkt_lock:
                    self._packets.append((t.decode("latin1"), payload))
            except (OSError, EOFError):
                if self._running:
                    self._log("state pump stopped")
                break

    def _pump_frames(self):
        """Queue each 'ready'; ack it back so the emulator renders the next one."""
        while self._running:
            try:
                b = self.ready.recv(1)
                if not b:
                    break
                self._frames += 1
                self._ready_q.put(self._frames)
                if not self.manual_frames:
                    self.reader.sendall(b"\x0a")
                    self._consumed += 1
            except OSError:
                if self._running:
                    self._log("frame pump stopped")
                break

    # ---------- input ----------
    def send(self, data: bytes):
        self.fin.sendall(data)

    def warp(self, scene: int, x: int = 0, y: int = 0, z: int = 0):
        """Debug warp to a scene via the game's own p.a(scene,x,y,z).

        Requires the MIDlet to be past the title screen (state initialised).
        """
        self.send(f"G {int(scene)} {int(x)} {int(y)} {int(z)}\n".encode("ascii"))
        self.wait_frames(2)

    def save_slot(self, slot: int = 1):
        """Force the MIDlet to write its current state to a RecordStore slot.

        The emulator interprets 'V' through -Dkem.bridge.save.hook (default p.c),
        so this works in scenes where the game's own UI offers no save command.
        """
        self.send(f"V {int(slot)}\n".encode("ascii"))
        self.wait_frames(2)

    def probe(self, spec: str, timeout: float = 8.0) -> str:
        """Read live MIDlet state through the bridge's reflection probe.

        spec is "Class#field.path", "Class#method(args)" or "#Class", optionally
        suffixed with ":N" to dump object fields N levels deep. Returns the text
        the emulator produced: "OK <value>" or "ERR <type>: <msg>".
        """
        self._probe_seq += 1
        rid = str(self._probe_seq)
        out = self.d / "probe.out"
        try:
            out.unlink()
        except OSError:
            pass
        self.send(f"Q {rid} {spec}\n".encode("utf-8"))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                text = out.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if text:
                first, _, rest = text.partition("\n")
                if first.strip() == rid:
                    return rest
            time.sleep(0.03)
        raise BridgeError(f"timeout waiting for probe reply ({spec})")

    def tap_key(self, code: int, hold: int = 4, settle: int | None = None):
        """Press and release one key, advancing frames across both edges.

        The MIDlet only sees input on frame boundaries, so down and up must be
        separated by real frames - otherwise the pair collapses into one tick and
        the key is dropped. In manual mode wait_frames() also acks each frame,
        which is what lets the emulator keep rendering.
        """
        if settle is None:
            settle = hold
        self.send(key("D", code))
        self.wait_frames(hold)
        self.send(key("U", code))
        self.wait_frames(settle)

    # ---------- state ----------
    def get_packets(self):
        with self._pkt_lock:
            out = list(self._packets)
            self._packets.clear()
        return out

    # ---------- frames ----------
    @property
    def frames(self) -> int:
        return self._frames

    def wait_frames(self, n: int = 1, timeout: float | None = None) -> int:
        """Advance exactly n frames.

        In manual_frames mode the emulator blocks inside repaint() until it gets
        the 'D' pulse, so merely watching the counter would deadlock after the
        first frame: every frame has to be consumed (read + ack) to let the
        emulator render the next one.
        """
        if self.manual_frames:
            for _ in range(n):
                self.read_frame(timeout=timeout)
            return self._frames
        target = self._frames + n
        deadline = None if timeout is None else time.time() + timeout
        while self._frames < target and self._running:
            if deadline and time.time() > deadline:
                raise BridgeError(f"timeout waiting for {n} frames (got {self._frames - (target - n)})")
            time.sleep(0.005)
        return self._frames

    def read_frame(self, out_path: str | None = None, timeout: float | None = None,
                   consume: bool | None = None) -> bytes:
        """Wait for one ready pulse, read the COMPLETE frame, then hand buffer back.

        In manual_frames mode this is the only thing that sends the 'D' pulse,
        so the frame is guaranteed stable (emulator cannot write while we read).
        """
        if consume is None:
            consume = self.manual_frames
        if self.manual_frames:
            try:
                self._ready_q.get(timeout=timeout)
            except queue.Empty:
                # A dead MIDlet thread shows up here as "no more frames". Attach the
                # tail of the emulator log, otherwise the real cause (an uncaught
                # exception inside the game) is invisible.
                self._drain_output(0.5)
                tail = "\n".join(self._log_tail[-12:])
                raise BridgeError("timeout waiting for a ready frame"
                                  + ("\n--- emulator log ---\n" + tail if tail else ""))
        elif self._frames == 0:
            self.wait_frames(1, timeout)
        raw = self.grab_frame_raw()
        if consume:
            self.reader.sendall(b"\x0a")
            self._consumed += 1
        if out_path:
            self.save_frame(raw, out_path)
        return raw

    def grab_frame_raw(self) -> bytes:
        """Return the current frame as RGBA8888.

        The emulator writes `ByteBuffer.putInt(argbPixel)`, i.e. big-endian
        0xAARRGGBB - bytes are A,R,G,B. Reading those as RGBA shifts every
        channel by one, which paints R with the always-255 alpha byte: the image
        looks washed out / bleached rather than wrong, so it is easy to miss.
        """
        self._screen.seek(0)
        data = self._screen.read(4 * self.w * self.h)
        if len(data) < 4:
            return data
        return self._argb_to_rgba(data)

    @staticmethod
    def _argb_to_rgba(data: bytes) -> bytes:
        out = bytearray(len(data))
        out[0::4] = data[1::4]  # R
        out[1::4] = data[2::4]  # G
        out[2::4] = data[3::4]  # B
        out[3::4] = data[0::4]  # A
        return bytes(out)

    def save_frame(self, raw: bytes, out_path: str):
        """Write RGBA8888 to PNG.

        Pillow is optional: if it is missing we still have to produce an image,
        otherwise a whole capture run ends with no output and no obvious reason.
        """
        try:
            from PIL import Image
            Image.frombytes("RGBA", (self.w, self.h), raw).save(out_path)
            return
        except ImportError:
            self._log("Pillow not installed - using the built-in PNG encoder")
        self._write_png(raw, out_path)

    def _write_png(self, raw: bytes, out_path: str):
        import zlib
        w, h = self.w, self.h
        stride = w * 4
        buf = raw[:stride * h].ljust(stride * h, b"\x00")
        rows = bytearray()
        for y in range(h):
            rows += b"\x00"  # filter type 0 (none)
            rows += buf[y * stride:(y + 1) * stride]

        def chunk(tag: bytes, data: bytes) -> bytes:
            body = tag + data
            return (struct.pack(">I", len(data)) + body
                    + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF))

        png = (b"\x89PNG\r\n\x1a\n"
               + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
               + chunk(b"IEND", b""))
        with open(out_path, "wb") as f:
            f.write(png)

    def grab_frame(self, out_path: str | None = None) -> bytes:
        """Backward-compatible snapshot of the current buffer (no ownership wait)."""
        raw = self.grab_frame_raw()
        if out_path:
            self.save_frame(raw, out_path)
        return raw

    # ---------- teardown ----------
    def stop(self):
        self._running = False
        for s in self._socks:
            try:
                s.close()
            except OSError:
                pass
        if self._screen:
            try:
                self._screen.close()
            except Exception:
                pass
        if self.proc:
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if getattr(self, "_logfh", None):
            try:
                self._logfh.close()
            except Exception:
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("jar")
    ap.add_argument("--width", type=int, default=240)
    ap.add_argument("--height", type=int, default=320)
    ap.add_argument("--java", default="java")
    ap.add_argument("--emu-jar", default="KEmulator-bridge.jar")
    ap.add_argument("--workdir", default=None,
                    help="工作目录（screen/property.txt 落在这里），默认=脚本所在目录")
    ap.add_argument("--port", type=int, default=28731)
    ap.add_argument("--bridge-dir", default=None)
    ap.add_argument("--rms", dest="rms_dir", help="RMS save directory (load an existing save)")
    ap.add_argument("--jad", help="optional JAD file")
    ap.add_argument("--device", help="device preset (e.g. SonyEricssonK800)")
    ap.add_argument("--manual-frames", action="store_true",
                    help="deterministic mode: only read_frame()/wait_frames consume frames")
    ap.add_argument("--boot-frames", type=int, default=60,
                    help="frames to render after launch before the first key (default 60)")
    ap.add_argument("--keys", default=None,
                    help="comma separated keys sent after boot. Names: "
                         "lsk/rsk/up/down/left/right/fire/0-9 (this title is "
                         "softkey-driven, fire does nothing), or raw J2ME keycodes. "
                         "Append :N to hold for N frames, e.g. \"lsk:8,rsk\"")
    ap.add_argument("--key-frames", type=int, default=4,
                    help="frames held/released per key (default 4)")
    ap.add_argument("--encoding", default="GBK",
                    help="JVM file.encoding for the MIDlet (GBK for Chinese J2ME games; "
                         "use UTF-8 or '' if captions come out garbled)")
    ap.add_argument("--font", default="Microsoft YaHei",
                    help="DefaultFont for the emulator; must contain CJK glyphs "
                         "(default Microsoft YaHei). Use --font '' to let it autodetect.")
    ap.add_argument("--wait-frames", type=int, default=0,
                    help="block until N frames rendered before snapshot")
    ap.add_argument("--warp", default=None,
                    help="debug warp to a scene: N or N,x,y,z (game must be in-game)")
    ap.add_argument("--trace", default="",
                    help="method trace filter: 'Class' or 'Class#method', comma separated")
    ap.add_argument("--fps", type=int, default=60,
                    help="frame rate written to FrameRate (default 60; 30 = smoother "
                         "captures, 0/120 = unlimited)")
    ap.add_argument("--save-slot", type=int, default=0,
                    help="force-save the current game state into RMS slot N "
                         "(1 or 2); then copy the rms dir for later --rms use")
    ap.add_argument("--snapshot", help="save captured frame to this PNG path")
    ap.add_argument("--log-file", default=None,
                    help="write the emulator's stdout to this file instead of a pipe")
    args = ap.parse_args()

    c = BridgeClient(args.jar, java=args.java, emu_jar=args.emu_jar,
                     width=args.width, height=args.height, workdir=args.workdir,
                     port=args.port, bridge_dir=args.bridge_dir, rms_dir=args.rms_dir,
                     jad=args.jad, device=args.device, manual_frames=args.manual_frames,
                     log_file=args.log_file, font=args.font,
                     encoding=args.encoding, fps=args.fps)
    try:
        c.start()
        if args.boot_frames:
            c.wait_frames(args.boot_frames, timeout=120)
        if args.keys:
            for spec in args.keys.split(","):
                spec = spec.strip()
                if not spec:
                    continue
                code_s, _, hold_s = spec.partition(":")
                code = parse_key_names(code_s)
                hold = int(hold_s) if hold_s.strip() else args.key_frames
                print(f"[bridge] key {code_s}={code} (hold {hold})", file=sys.stderr)
                c.tap_key(code, hold, args.key_frames)
        if args.wait_frames:
            c.wait_frames(args.wait_frames, timeout=60)
        if args.warp:
            spec = [int(v) for v in args.warp.split(",")]
            c.warp(*(spec + [0, 0, 0])[0:4])
        if args.save_slot:
            c.save_slot(args.save_slot)
        print(f"[bridge] frames={c.frames} packets={[t for t,_ in c.get_packets()]}",
              file=sys.stderr)
        if args.snapshot:
            raw = c.read_frame(args.snapshot) if args.manual_frames else c.grab_frame(args.snapshot)
            print(f"[bridge] saved {args.snapshot} ({len(raw)} bytes)", file=sys.stderr)
    except BridgeError as e:
        print(f"[bridge] ERROR: {e}", file=sys.stderr)
        raise SystemExit(2)
    finally:
        c.stop()


if __name__ == "__main__":
    main()
