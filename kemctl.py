#!/usr/bin/env python3
"""
kemctl - 命令行遥控已在运行的 KEmulator 网页控制台。

前提：先双击 run_gui.bat 启动控制台（窗口别关）。本工具只通过 HTTP
跟它说话，不会自己拉起模拟器，所以你和 AI 可以共享同一个游戏进程。

常用：
  python kemctl.py status                 # 是否在跑、帧数、RMS 目录
  python kemctl.py look                   # 抓当前画面到 shots/look_时间.png
  python kemctl.py look out.png           # 抓到你指定的路径
  python kemctl.py key lsk                # 按一下左软键
  python kemctl.py seq lsk,6,lsk --delay 0.8
  python kemctl.py warp 7                 # 调试传送到场景 7
  python kemctl.py save 1                 # 存到槽 1
  python kemctl.py cp scene07             # 当前存档目录存成检查点
  python kemctl.py load checkpoints/scene07
  python kemctl.py start --rms checkpoints/scene07 --fps 60
  python kemctl.py watch 8                # 观察 8 秒帧率
  python kemctl.py stop
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_BASE = "http://127.0.0.1:8765"


def call(base, path, timeout=30):
    url = base.rstrip("/") + path
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read()


def call_text(base, path, timeout=30):
    return call(base, path, timeout).decode("utf-8", "replace")


def cmd_status(base, args):
    s = json.loads(call_text(base, "/api/status"))
    print(f"运行中   : {'是' if s['running'] else '否'}")
    print(f"累计帧数 : {s['frames']}")
    print(f"存档目录 : {s['rms']}")
    if s.get("error"):
        print(f"错误     : {s['error']}")
    return 0


def cmd_look(base, args):
    base_dir = Path(args.dir) if args.dir else HERE / "shots"
    if args.path:
        out = Path(args.path)
        if not out.is_absolute():
            out = base_dir / out
    else:
        base_dir.mkdir(parents=True, exist_ok=True)
        out = base_dir / time.strftime("look_%H%M%S.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    data = call(base, f"/api/frame.png?t={time.time_ns()}", timeout=20)
    out.write_bytes(data)
    print(str(out.resolve()))
    print(f"({len(data)} bytes)")
    return 0


def cmd_key(base, args):
    for _ in range(max(1, args.repeat)):
        txt = call_text(base, "/api/key?name=" + urllib.parse.quote(args.name))
        if txt.strip() != "ok":
            print(txt)
            return 1
        if args.repeat > 1:
            time.sleep(args.interval)
    if args.wait:
        time.sleep(args.wait)
    print(f"ok {args.name}" + (f" x{args.repeat}" if args.repeat > 1 else ""))
    return 0


def cmd_seq(base, args):
    names = [n.strip() for n in args.names.split(",") if n.strip()]
    for i, n in enumerate(names, 1):
        txt = call_text(base, "/api/key?name=" + urllib.parse.quote(n))
        print(f"[{i}/{len(names)}] {n} -> {txt.strip()}")
        if txt.strip() != "ok":
            return 1
        if i < len(names):
            time.sleep(args.delay)
    return 0


def cmd_record(base, args):
    if args.action == "stop":
        print(call_text(base, "/api/record?stop=1"))
    else:
        print(call_text(base, f"/api/record?fps={args.fps}&seconds={args.seconds}"))
    return 0


def cmd_probe(base, args):
    print(call_text(base, "/api/probe?q=" + urllib.parse.quote(args.spec)))
    return 0


def cmd_warp(base, args):
    print(call_text(base, "/api/warp?scene=" + urllib.parse.quote(args.spec)))
    return 0


def cmd_save(base, args):
    print(call_text(base, "/api/save?slot=" + str(args.slot)))
    return 0


def cmd_cp(base, args):
    print(call_text(base, "/api/checkpoint?name=" + urllib.parse.quote(args.name)))
    return 0


def _start_params(base, args):
    q = {}
    for k in ("jar", "java", "rms", "port", "fps", "trace"):
        v = getattr(args, k, None)
        if v is not None:
            q[k] = str(v)
    return ("?" + urllib.parse.urlencode(q)) if q else ""


def cmd_start(base, args):
    print(call_text(base, "/api/start" + _start_params(base, args), timeout=120))
    return 0


def cmd_load(base, args):
    if not args.rms:
        print("请用 --rms 指定检查点目录")
        return 2
    print(call_text(base, "/api/loadsave" + _start_params(base, args), timeout=180))
    return 0


def cmd_stop(base, args):
    print(call_text(base, "/api/stop"))
    return 0


def cmd_watch(base, args):
    end = time.time() + args.seconds
    prev = None
    while time.time() < end:
        s = json.loads(call_text(base, "/api/status"))
        f = s["frames"]
        if prev is not None:
            print(f"帧 {f:>8}  (+{f - prev})")
        prev = f
        time.sleep(1.0)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kemctl", description="遥控 KEmulator 网页控制台")
    ap.add_argument("--url", default=DEFAULT_BASE, help=f"控制台地址，默认 {DEFAULT_BASE}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="查询运行状态").set_defaults(fn=cmd_status)

    p = sub.add_parser("look", help="抓当前画面并打印路径")
    p.add_argument("path", nargs="?", help="输出文件名（相对 --dir）")
    p.add_argument("--dir", help="输出目录，默认 ./shots")
    p.set_defaults(fn=cmd_look)

    p = sub.add_parser("key", help="按一个键")
    p.add_argument("name", help="lsk/rsk/up/down/left/right/fire/0-9/*/#")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--interval", type=float, default=0.25)
    p.add_argument("--wait", type=float, default=0.0, help="按完后等待几秒")
    p.set_defaults(fn=cmd_key)

    p = sub.add_parser("seq", help="按顺序连按多个键")
    p.add_argument("names", help="逗号分隔，如 lsk,6,lsk")
    p.add_argument("--delay", type=float, default=0.8)
    p.set_defaults(fn=cmd_seq)

    p = sub.add_parser("record", help="帧录像：录成 PNG 序列并合成 GIF")
    p.add_argument("action", choices=["start", "stop"], nargs="?", default="start")
    p.add_argument("--fps", type=int, default=10)
    p.add_argument("--seconds", type=int, default=0, help="0 = 一直录，直到 record stop")
    p.set_defaults(fn=cmd_record)

    p = sub.add_parser("probe", help="读取运行时内存（验证反编译结果）")
    p.add_argument("spec", help="p#a:1（静态字段，展开1层）/ p#a.i / p#f(3,1) / #p（全部静态字段）")
    p.set_defaults(fn=cmd_probe)

    p = sub.add_parser("warp", help="调试传送到场景")
    p.add_argument("spec", help="场景ID 或 场景ID,x,y,z")
    p.set_defaults(fn=cmd_warp)

    p = sub.add_parser("save", help="强制存档到槽位")
    p.add_argument("slot", nargs="?", default="1", choices=["1", "2"])
    p.set_defaults(fn=cmd_save)

    p = sub.add_parser("cp", help="把当前存档目录存为检查点")
    p.add_argument("name", help="检查点名（或绝对路径）")
    p.set_defaults(fn=cmd_cp)

    def add_start_args(sp):
        sp.add_argument("--jar")
        sp.add_argument("--java")
        sp.add_argument("--rms")
        sp.add_argument("--port")
        sp.add_argument("--fps")
        sp.add_argument("--trace", help="方法追踪过滤，如 p#c 或 ab")

    p = sub.add_parser("start", help="启动 / 重启游戏")
    add_start_args(p)
    p.set_defaults(fn=cmd_start)

    p = sub.add_parser("load", help="读取检查点并自动进游戏")
    add_start_args(p)
    p.set_defaults(fn=cmd_load)

    sub.add_parser("stop", help="停止游戏进程").set_defaults(fn=cmd_stop)

    p = sub.add_parser("watch", help="观察帧数增长")
    p.add_argument("seconds", nargs="?", type=float, default=10)
    p.set_defaults(fn=cmd_watch)

    args = ap.parse_args(argv)
    try:
        return args.fn(args.url, args)
    except urllib.error.URLError as e:
        print(f"连不上控制台 {args.url} —— 先双击 run_gui.bat 启动它。（{e.reason}）")
        return 3
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
