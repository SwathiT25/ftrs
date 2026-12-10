#!/usr/bin/env python3
"""Gather EVERY settings file of the V.2 stack into ONE file (fortress.env), so it can be handed to the person who runs
the stack on another server. Run on the CURRENT server:

    python3 deploy/env_collect.py --root ~/fortress-v2 --out ~/fortress-v2/fortress.env

- Finds every *.env / .env / *.env.* file, every *.pw file and every file of a secrets* folder under --root (skips *.example, *.template, *.bak*, .git, node_modules and the
  folders in SKIP_DIRS) and stores each one verbatim under a "#### FILE: <path relative to root>" line.
- Host-specific values become placeholders so the file works on any server:
      <root path> -> @@FORTRESS_ROOT@@        <this server's IP> -> @@HOST_IP@@
  env_split.py puts the new server's values back (from the FORTRESS_ROOT= / HOST_IP= lines at the top).
- Prints only file names, key counts and WARNINGS (keys whose value names a path outside --root). Never values.
- The output is SECRET: written with mode 600. Never commit it, never paste it into chat or e-mail.
"""
import argparse
import datetime
import os
import re
import socket
import sys

SKIP_DIRS = {".git", "node_modules", "opensearch-test", "__pycache__", ".venv", "venv", "_move", "_export"}   # _move / _export hold earlier bundles and the git snapshot
SKIP_SUFFIX = (".example", ".template", ".sample")
CODE_SUFFIX = (".md", ".sh", ".py", ".sql", ".yml", ".yaml", ".json", ".txt")   # repo files that sit in secrets* folders
# Secret files whose suffix (.yml / .json) would otherwise be taken for code (paths relative to --root); added 10/12/2026
EXTRA_FILES = ("teamrepo/infra/monitoring/secrets/sql_exporter.yml", "teamrepo/deploy/app-fortress/.state.json")
NAME_RE = re.compile(r"^\.env$|^\.env\..+|.+\.env$|.+\.env\..+")
KEY_RE = re.compile(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)")
OUTSIDE_RE = re.compile(r"(^|[\"'\s=:])/home/[^@]")


def wanted(name, folder):
    if name.endswith(SKIP_SUFFIX + CODE_SUFFIX) or ".bak" in name or name.startswith(("README", ".git")):
        return False
    # every file of a secrets folder (passwords, API token), *.pw anywhere, and every env file
    return os.path.basename(folder).startswith("secrets") or name.endswith(".pw") or bool(NAME_RE.match(name))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="folder holding teamrepo/, social-live-copy/, ... (e.g. ~/fortress-v2)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--host-ip", default="", help="this server's LAN IP (becomes @@HOST_IP@@)")
    a = ap.parse_args()
    root = os.path.realpath(os.path.expanduser(a.root))
    ip = a.host_ip or socket.gethostbyname(socket.gethostname())
    out_real = os.path.realpath(os.path.expanduser(a.out))

    files = []
    for d, dirs, names in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS)
        for n in sorted(names):
            p = os.path.join(d, n)
            if wanted(n, d) and os.path.isfile(p) and not os.path.islink(p) and os.path.realpath(p) != out_real:
                files.append(p)
    for rel in EXTRA_FILES:
        p = os.path.join(root, rel)
        if os.path.isfile(p) and not os.path.islink(p) and p not in files:
            files.append(p)

    s = ("# Fortress V.2 - every settings file of the stack in ONE file. SECRET: chmod 600, never commit, never e-mail.\n"
         f"# Collected {datetime.datetime.now():%d/%m/%Y %H:%M} from {len(files)} files. On the new server:\n"
         "#   python3 deploy/env_split.py --in fortress.env      (writes each file back under FORTRESS_ROOT, mode 600)\n"
         "# Edit ONLY the two lines below for the new server; everything else keeps pointing where it points today.\n"
         f"FORTRESS_ROOT={root}\nHOST_IP={ip}\n\n")
    warn = []
    for p in files:
        rel = os.path.relpath(p, root)
        with open(p, encoding="utf-8", errors="surrogateescape", newline="") as fh:
            body = fh.read()
        if body.startswith("#### FILE: ") or "\n#### FILE: " in body:   # an earlier fortress.env bundle: never nest it
            print(f"  skip      {rel} (an earlier bundle)")
            continue
        body = body.replace(root, "@@FORTRESS_ROOT@@").replace(ip, "@@HOST_IP@@")
        nkeys = 0
        for line in body.splitlines():
            m = KEY_RE.match(line)
            if not m:
                continue
            nkeys += 1
            if OUTSIDE_RE.search(m.group(2)):
                warn.append(f"{rel}: {m.group(1)} names a path outside the root")
        print(f"  {nkeys:3d} keys  {rel}")
        s += f"#### FILE: {rel}\n"
        s += body if (body == "" or body.endswith("\n")) else body + "\n#### NO-FINAL-NEWLINE\n"
        s += "#### END\n"

    fd = os.open(out_real, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
        fh.write(s)
    os.chmod(out_real, 0o600)
    print(f"wrote {out_real} ({len(files)} files, mode 600)")
    for w in warn:
        print("  WARNING", w)


if __name__ == "__main__":
    sys.exit(main())
