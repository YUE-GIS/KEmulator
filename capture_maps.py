#!/usr/bin/env python3
"""
Drive the emulator from a chat/agent loop and capture one PNG per game screen.

Why this exists: the map-by-map comparison needs a *stable* screenshot of every
map. Typing blind key sequences is fragile, so this tool works step by step --
send an input, let the emulator settle for a known number of frames, save a PNG,
look at it, decide the next input. Every action starts from a fully rendered
frame, so captures are byte-comparable between runs.

Modes
  interactive : type one command per line, see the frame each time
  --plan FILE : replay a recorded JSON plan (list of steps) unattended

Interactive commands
  k <code>        press+release a key by J2ME keycode (-6 left softkey, -7 right,
                  -1..-9 softkeys, 48..57 digits, 13 enter, arrows via keycode)
  d <code>        key down only (for hold-and-repeat scrolling)
  u <code>        key up
  t <x> <y>       pointer tap
  w <n>           settle n frames, no input
  s [name]        save the current frame as PNG
  save [slot]     force-save the GAME STATE into RMS slot 1/2
  warp N[,x,y,z]  debug warp to scene N (must already be in-game)
  j <path>        run a JSON plan file from here on
  q               quit

Examples
  python capture_maps.py gsxj3.jar --rms ..\\kemsaves\\map07 --out shots
  python capture_maps.py gsxj3.jar --plan plan_s0.json --out shots
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from bridge_client import BridgeClient, BridgeError, key, tap, parse_key_names

DEFAULT_SETTLE = 10


class Session:
    def __init__(self, client, out_dir: Path, settle: int, record_path: Path | None):
        self.c = client
        self.out = out_dir
        self.settle = settle
        self.record_path = record_path
        self.steps = []
        self.shot_index = 0

    # ---- primitives ----
    def press(self, code: int, hold_frames: int = 0):
        # Down and up must be separated by real frames: the MIDlet only samples
        # input on frame boundaries, so an immediate release is dropped.
        hold = hold_frames or 4
        self.c.send(key("D", code))
        self.c.wait_frames(hold, timeout=30)
        self.c.send(key("U", code))
        self._step({"op": "key", "code": code, "hold": hold})
        self.settle_frames()

    def tap(self, x: int, y: int):
        self.c.send(tap(0, "D", x, y))
        self.c.wait_frames(3, timeout=30)
        self.c.send(tap(0, "U", x, y))
        self._step({"op": "tap", "x": x, "y": y})
        self.settle_frames()

    def settle_frames(self, n: int | None = None):
        n = self.settle if n is None else n
        if n > 0:
            self.c.wait_frames(n, timeout=60)
        self._step({"op": "wait", "frames": n})

    def save(self, name: str | None = None) -> Path:
        if not name:
            self.shot_index += 1
            name = f"shot{self.shot_index:03d}"
        if not name.lower().endswith(".png"):
            name += ".png"
        path = self.out / name
        self.c.read_frame(str(path))
        # read_frame() handed the buffer back; the next frame is already coming.
        self._step({"op": "shot", "name": path.name})
        print(f"[shot] {path}  (frame #{self.c.frames})", flush=True)
        return path

    def _step(self, step):
        self.steps.append(step)

    def save_plan(self):
        if not self.record_path:
            return
        self.record_path.write_text(
            json.dumps({"steps": self.steps}, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"[plan] recorded {len(self.steps)} steps -> {self.record_path}", flush=True)

    # ---- plan replay ----
    def run_plan(self, path: Path):
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        steps = data["steps"] if isinstance(data, dict) else data
        for st in steps:
            op = st.get("op")
            if op == "key":
                self.press(parse_key_names(str(st["code"])), int(st.get("hold", 0)))
            elif op == "tap":
                self.tap(int(st["x"]), int(st["y"]))
            elif op == "wait":
                self.settle_frames(int(st.get("frames", 0)))
            elif op == "shot":
                self.save(st.get("name"))
            else:
                print(f"[plan] skip unknown op {op!r}", flush=True)


def interactive(sess: Session):
    print("commands: k/d/u <code> | t <x> <y> | w <n> | s [name] | j <plan> | q", flush=True)
    while True:
        try:
            line = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if not line:
            continue
        parts = line.split()
        cmd, args = parts[0].lower(), parts[1:]
        try:
            if cmd == "q":
                return
            if cmd == "k":
                sess.press(parse_key_names(args[0]))
            elif cmd == "d":
                sess.c.send(key("D", parse_key_names(args[0])))
            elif cmd == "u":
                sess.c.send(key("U", parse_key_names(args[0])))
            elif cmd == "t":
                sess.tap(int(args[0]), int(args[1]))
            elif cmd == "w":
                sess.settle_frames(int(args[0]) if args else None)
            elif cmd == "s":
                sess.save(args[0] if args else None)
            elif cmd == "warp":
                spec = [int(v) for v in args[0].split(",")]
                sess.c.warp(*(spec + [0, 0, 0])[0:4])
                print(f"[warp] -> {args[0]}", flush=True)
            elif cmd == "save":
                sess.c.save_slot(int(args[0]) if args else 1)
                print(f"[save] forced game state into RMS slot {args[0] if args else 1}", flush=True)
            elif cmd == "j":
                sess.run_plan(Path(args[0]))
            else:
                print("unknown command", flush=True)
        except BridgeError as e:
            print(f"[error] {e}", flush=True)
        except (IndexError, ValueError) as e:
            print(f"[usage] {e}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("jar")
    ap.add_argument("--java", default="java", help="path to JRE 8 java.exe")
    ap.add_argument("--emu-jar", default="KEmulator-bridge.jar")
    ap.add_argument("--workdir", default=".")
    ap.add_argument("--width", type=int, default=240)
    ap.add_argument("--height", type=int, default=320)
    ap.add_argument("--device", default=None, help="device preset, e.g. SonyEricssonK800")
    ap.add_argument("--rms", dest="rms_dir", default=None, help="prepared RMS save dir")
    ap.add_argument("--jad", default=None)
    ap.add_argument("--port", type=int, default=28731)
    ap.add_argument("--fps", type=int, default=60,
                    help="frame rate (default 60; lower = smoother captures, "
                         "higher = smoother play)")
    ap.add_argument("--out", default="shots", help="PNG output directory")
    ap.add_argument("--settle", type=int, default=DEFAULT_SETTLE,
                    help="frames to render after each input (default 10)")
    ap.add_argument("--boot-frames", type=int, default=90,
                    help="frames to wait after launch before the first prompt")
    ap.add_argument("--plan", default=None, help="replay this JSON plan, then exit")
    ap.add_argument("--record", default=None, help="write every step to this JSON file")
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    c = BridgeClient(args.jar, java=args.java, emu_jar=args.emu_jar, fps=args.fps,
                     width=args.width, height=args.height, workdir=args.workdir,
                     port=args.port, rms_dir=args.rms_dir, jad=args.jad,
                     device=args.device, manual_frames=True)
    sess = Session(c, out_dir, args.settle,
                   Path(args.record).resolve() if args.record else None)
    try:
        c.start()
        print(f"[bridge] {c.w}x{c.h}, settling {args.boot_frames} frames", flush=True)
        c.wait_frames(args.boot_frames, timeout=120)
        sess.save("boot")
        if args.plan:
            sess.run_plan(Path(args.plan))
        else:
            interactive(sess)
        sess.save_plan()
    except BridgeError as e:
        print(f"[bridge] ERROR: {e}", file=sys.stderr, flush=True)
        log = c.emulator_log(30)
        if log:
            print("--- emulator log ---\n" + log, file=sys.stderr, flush=True)
        raise SystemExit(2)
    finally:
        c.stop()


if __name__ == "__main__":
    main()
