#!/usr/bin/env python3
"""Write every settings file back out of the ONE file made by env_collect.py. Run on the NEW server:

    python3 deploy/env_split.py --in fortress.env                 # writes under FORTRESS_ROOT (top of the file)
    python3 deploy/env_split.py --in fortress.env --dry-run       # only list what it would write
    python3 deploy/env_split.py --in fortress.env --root /tmp/x   # write somewhere else (tests)

Edit FORTRESS_ROOT= and HOST_IP= at the top of fortress.env first. A file that would change is backed up as
<file>.bak-<date>. Files are written with mode 600. Prints names and key counts only, never values.
"""
import argparse
import datetime
import os
import re
import shutil
import sys

KEY_RE = re.compile(r"\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*\s*=")
FILE_RE = re.compile(r"#### FILE: (.+)$")
NL = "\n"


def parse(path):
    head, files, cur, buf = {}, [], None, []
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fh:
        lines = fh.read().split(NL)
    for line in lines:
        if cur is None:
            m = FILE_RE.match(line)
            if m:
                cur, buf = m.group(1), []
            elif line.startswith(("FORTRESS_ROOT=", "HOST_IP=")):
                k, v = line.split("=", 1)
                head[k] = v.strip()
            continue
        if line == "#### END":
            if buf and buf[-1] == "#### NO-FINAL-NEWLINE":
                body = NL.join(buf[:-1])
            else:
                body = "".join(x + NL for x in buf)
            files.append((cur, body))
            cur = None
        else:
            buf.append(line)
    if cur is not None:
        sys.exit(f"file block not closed: {cur}")
    return head, files


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", required=True)
    ap.add_argument("--root", default="", help="write under this folder instead of FORTRESS_ROOT")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    head, files = parse(a.inp)
    root = os.path.expanduser(a.root or head.get("FORTRESS_ROOT", ""))
    ip = head.get("HOST_IP", "")
    if not root or not ip:
        sys.exit("FORTRESS_ROOT= and HOST_IP= must be set at the top of the file")
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    for rel, body in files:
        if rel.startswith("/") or ".." in rel.split("/"):
            sys.exit(f"refusing a path outside the root: {rel}")
        body = body.replace("@@FORTRESS_ROOT@@", root).replace("@@HOST_IP@@", ip)
        dst = os.path.join(root, rel)
        n = sum(1 for x in body.splitlines() if KEY_RE.match(x))
        print(f"  {'would write' if a.dry_run else 'write'} {n:3d} keys  {rel}")
        if a.dry_run:
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst):
            with open(dst, encoding="utf-8", errors="surrogateescape", newline="") as fh:
                if fh.read() == body:
                    continue
            shutil.copy2(dst, f"{dst}.bak-{stamp}")
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            fh.write(body)
        os.chmod(dst, 0o600)
    print(f"{len(files)} files {'listed' if a.dry_run else 'written'} under {root}")


if __name__ == "__main__":
    sys.exit(main())
