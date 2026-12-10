#!/usr/bin/env python3
"""
Inspect, diff and clone KEmulator RMS save directories.

Layout written by KEmulator:
    rms/<b64 midlet app id>/<b64 recordstore name>/{idx, <record files>}

Typical use for the 88-map capture:
  1. take two saves that differ only by map and let diff point at the bytes
       python rms_tool.py diff saves/map07 saves/map12
  2. once the map id offset is known, generate one save per map
       python rms_tool.py sweep saves/map07 out/ --file <store>/<record> \
           --offset 41 --width 1 --start 0 --count 88
  3. run each with:  bridge_client.py game.jar --rms out/007 ...
"""

import argparse
import base64
import shutil
from pathlib import Path


def pretty(name: str) -> str:
    """'U2F2ZTQz' -> 'U2F2ZTQz (Save43)' when the base64 decodes to text."""
    try:
        raw = base64.urlsafe_b64decode(name + "=" * (-len(name) % 4))
        txt = raw.decode("utf-8")
        if txt and txt.isprintable():
            return f"{name} ({txt})"
    except Exception:
        pass
    return name


def files(root: Path):
    return {p.relative_to(root): p for p in sorted(root.rglob("*")) if p.is_file()}


def cmd_list(args):
    root = Path(args.rms).resolve()
    if not root.is_dir():
        raise SystemExit(f"not a directory: {root}")
    total = 0
    for rel, path in files(root).items():
        parts = rel.parts
        store = pretty(parts[-2]) if len(parts) >= 2 else "?"
        print(f"{str(rel):55s} {path.stat().st_size:7d}  store={store}")
        total += 1
    print(f"-- {total} files under {root}")


def cmd_checkpoint(args):
    """Copy a live RMS directory into a named checkpoint for later --rms use."""
    src, dst = Path(args.src).resolve(), Path(args.dst).resolve()
    if not src.is_dir():
        raise SystemExit(f"not a directory: {src}")
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    n = sum(1 for _ in dst.rglob("*") if _.is_file())
    print(f"checkpoint: {src} -> {dst}  ({n} files)")
    print(f"restore with: bridge_client.py <jar> --rms {dst}")


def cmd_diff(args):
    a, b = Path(args.a).resolve(), Path(args.b).resolve()
    fa, fb = files(a), files(b)
    only_a = sorted(set(fa) - set(fb))
    only_b = sorted(set(fb) - set(fa))
    for rel in only_a:
        print(f"only in A: {rel}")
    for rel in only_b:
        print(f"only in B: {rel}")

    printed = 0
    for rel in sorted(set(fa) & set(fb)):
        da, db = fa[rel].read_bytes(), fb[rel].read_bytes()
        if da == db:
            continue
        print(f"\n== {rel}  ({len(da)} vs {len(db)} bytes)")
        if len(da) != len(db):
            print("   size differs - a record was added/removed, not just a value change")
        for i in range(min(len(da), len(db))):
            if da[i] != db[i]:
                print(f"   offset {i:6d}  0x{i:04x}   A={da[i]:02x}  B={db[i]:02x}")
                printed += 1
                if printed >= args.max:
                    print(f"   ... stopped after {args.max} differing bytes (--max to raise)")
                    return
    if printed == 0 and not only_a and not only_b:
        print("identical")


def apply_value(buf: bytearray, offset: int, value: int, width: int, little_endian: bool):
    if offset + width > len(buf):
        raise SystemExit(f"offset {offset}+{width} beyond a {len(buf)}-byte record")
    buf[offset:offset + width] = value.to_bytes(width, "little" if little_endian else "big")


def cmd_sweep(args):
    src, out = Path(args.src).resolve(), Path(args.out).resolve()
    files_src = files(src)
    if args.file not in {str(r).replace("\\", "/") for r in files_src}:
        print("available files:")
        for rel in files_src:
            print("  ", str(rel).replace("\\", "/"))
        raise SystemExit(f"--file {args.file!r} not found")

    target = next(p for r, p in files_src.items() if str(r).replace("\\", "/") == args.file)
    base = bytearray(target.read_bytes())
    if args.show is None and args.count <= 0:
        raise SystemExit("nothing to do: pass --count or --show")

    if args.show is not None:
        start = max(0, args.show - 8)
        chunk = base[start:args.show + 8 + args.width]
        print(f"around offset {args.show}: {chunk.hex(' ')}")
        return

    out.mkdir(parents=True, exist_ok=True)
    width = args.width
    for i in range(args.count):
        value = args.start + i * args.step
        dst = out / f"{i:03d}"
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)
        f = dst / target.relative_to(src)
        buf = bytearray(f.read_bytes())
        apply_value(buf, args.offset, value, width, args.le)
        f.write_bytes(buf)
        print(f"{dst.name}: {args.offset:#06x} = {value} (0x{value:0{width*2}x})")
    print(f"-- wrote {args.count} saves to {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="show the record stores and records in a save dir")
    p.add_argument("rms")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("checkpoint", help="copy a live RMS dir into a reusable save")
    p.add_argument("src", help="live rms dir, e.g. artifact/runtime/rms")
    p.add_argument("dst", help="checkpoint dir to create")
    p.set_defaults(func=cmd_checkpoint)

    p = sub.add_parser("diff", help="byte-diff two save dirs (finds the map id)")
    p.add_argument("a")
    p.add_argument("b")
    p.add_argument("--max", type=int, default=40, help="stop after N differing bytes")
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("sweep", help="clone a save N times, writing a counter at an offset")
    p.add_argument("src")
    p.add_argument("out")
    p.add_argument("--file", required=True, help="record path relative to the save dir")
    p.add_argument("--offset", type=int, required=True)
    p.add_argument("--width", type=int, default=1, choices=[1, 2, 4])
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--step", type=int, default=1)
    p.add_argument("--count", type=int, default=0)
    p.add_argument("--le", action="store_true", help="little endian (J2ME DataOutputStream is big)")
    p.add_argument("--show", type=int, default=None,
                   help="just print the bytes around this offset in the source record")
    p.set_defaults(func=cmd_sweep)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
