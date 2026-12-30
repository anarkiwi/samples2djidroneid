#!/usr/bin/env python3
"""Normalize CRLF -> LF in source files so git patches apply identically on Windows.

Usage: python normalize_lf.py <root_dir> <ext1> [<ext2> ...]
Example: python normalize_lf.py D:\\research\\dji_droneid .m
"""
import os
import sys


def main() -> int:
    root = sys.argv[1]
    exts = tuple("." + e.lstrip(".").lower() for e in sys.argv[2:])
    changed = 0
    for dirpath, dirnames, filenames in os.walk(root):
        if ".git" in dirnames:
            dirnames.remove(".git")
        for fn in filenames:
            if exts and not fn.lower().endswith(exts):
                continue
            p = os.path.join(dirpath, fn)
            try:
                with open(p, "rb") as f:
                    b = f.read()
                if b"\r\n" in b:
                    with open(p, "wb") as f:
                        f.write(b.replace(b"\r\n", b"\n"))
                    changed += 1
            except OSError:
                pass
    print(f"[lf] normalized {changed} file(s) under {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
