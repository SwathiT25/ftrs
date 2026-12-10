"""Blank credentials in imported upstream code. Lane code is imported as-is EXCEPT this step: committed
secrets must never enter fortress-collectors. Records file:line:rule (never the value) in SCRUBBED.txt.
Rules: DSN passwords; getenv("<SECRET_KEY>", "literal") defaults -> ""; quoted literals assigned to
secret-named keys -> "REDACTED"; KEY=value lines in docs/env/shell/yaml/sql; exact known values (--values)."""
import argparse, os, re
SECRET_KEY = r"[A-Za-z0-9_]*(?:PASSWORD|PASSWD|PWD|SECRET|TOKEN|API_KEY|APIKEY|AUTH_KEY|ACCESS_KEY)[A-Za-z0-9_]*"
KEEP = {"bearer", "refresh_token", "access_token", "password", "token", "secret", "redacted", "changeme", "none", "null"}
TEXTY = (".md", ".env", ".example", ".sh", ".yml", ".yaml", ".sql", ".txt", ".ini", ".cfg", ".conf", ".service", ".toml")
R_DSN = re.compile(r"([a-z][a-z0-9+]*://[^\s:/@'\"]+:)([^\s@'\"]{3,})(@)")
R_GETENV = re.compile(r"""((?:getenv|environ\.get|\.get)\(\s*["'](""" + SECRET_KEY + r""")["']\s*,\s*)(["'])([^"']{4,})\3""")
R_QUOTED = re.compile(r"""(\b(""" + SECRET_KEY + r""")\b["']?\s*[:=]\s*)(["'])([^"'\s]{6,})\3""", re.I)
R_PLAIN = re.compile(r"""^(\s*(?:export\s+)?(""" + SECRET_KEY + r""")\s*[:=]\s*)([^\s"'#$<{][^\s#]{5,})\s*$""", re.I)

def placeholder(v: str) -> bool:
    return v.lower() in KEEP or v.startswith(("${", "<", "***", "os.", "{")) or "REDACTED" in v or v.lower().startswith(("your", "example", "xxx"))

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("root"); ap.add_argument("--values", nargs="*", default=[])
    a = ap.parse_args()
    known = set()
    for f in a.values:
        for line in open(f, encoding="utf-8", errors="replace"):
            m = re.match(r"\s*" + SECRET_KEY + r"\s*=\s*['\"]?([^\s'\"#]+)", line, re.I) or re.match(r"(?i)\s*password\s*:\s*(\S+)", line)
            if m and len(m.group(1)) >= 8:
                known.add(m.group(1))
    log = []
    for dp, dns, fns in os.walk(a.root):
        dns[:] = [d for d in dns if d not in {".git", "node_modules", "__pycache__"}]
        for fn in fns:
            p = os.path.join(dp, fn); rel = os.path.relpath(p, a.root).replace(os.sep, "/")
            if fn in ("UPSTREAM", "SCRUBBED.txt"):
                continue
            try:
                raw = open(p, "rb").read(); text = raw.decode("utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            crlf = "\r\n" in text
            lines = text.replace("\r\n", "\n").split("\n"); changed = False
            for i, line in enumerate(lines):
                new = line
                new = R_DSN.sub(lambda m: m.group(0) if placeholder(m.group(2)) else (log.append(f"{rel}:{i+1}:dsn") or m.group(1) + "REDACTED" + m.group(3)), new)
                new = R_GETENV.sub(lambda m: m.group(0) if placeholder(m.group(4)) else (log.append(f"{rel}:{i+1}:getenv-default") or m.group(1) + m.group(3) * 2), new)
                new = R_QUOTED.sub(lambda m: m.group(0) if placeholder(m.group(4)) or m.group(4).lower() == m.group(2).lower() or "(" in m.group(4)
                                   else (log.append(f"{rel}:{i+1}:literal") or m.group(1) + m.group(3) + "REDACTED" + m.group(3)), new)
                if fn.endswith(TEXTY) or fn.startswith(".env"):
                    new = R_PLAIN.sub(lambda m: m.group(0) if placeholder(m.group(3)) else (log.append(f"{rel}:{i+1}:plain") or m.group(1) + "REDACTED"), new)
                for v in known:
                    if v in new:
                        new = new.replace(v, "REDACTED"); log.append(f"{rel}:{i+1}:known-value")
                if new != line:
                    lines[i] = new; changed = True
            if changed:
                out = "\n".join(lines)
                open(p, "wb").write((out.replace("\n", "\r\n") if crlf else out).encode("utf-8"))
    with open(os.path.join(a.root, "SCRUBBED.txt"), "w", encoding="utf-8", newline="\n") as f:   # LF on Windows too
        f.write("# Credentials blanked at import (file:line:rule). Values are never recorded.\n" + "\n".join(log) + "\n")
    print(f"scrubbed {len(log)} spot(s) in {a.root}")

if __name__ == "__main__":
    main()
