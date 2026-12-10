"""Fail if the tree holds credentials. Patterns: DSNs with passwords, password/token/key assignments with
literal values, private keys, session/cookie files. Optional --values FILE(s): exact known secret values
(e.g. from the local vault), matched without ever printing them. Exit 1 on any finding.
usage: python tools/secret_scan.py <dir> [--values file ...] [--allow path-substring ...]"""
import argparse, os, re, sys
PATTERNS = [
    ("dsn-with-password", re.compile(r"[a-z][a-z0-9+]*://[^\s:/@'\"]+:([^\s@'\"]{3,})@")),
    ("assignment", re.compile(r"(?i)\b[A-Z0-9_]*(PASSWORD|PASSWD|PWD|SECRET|TOKEN|API_KEY|APIKEY|AUTH_KEY)[A-Z0-9_]*\b\s*[:=]\s*['\"]?([^\s'\"#,)}]{6,})")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer", re.compile(r"(?i)bearer\s+[a-z0-9._\-]{20,}")),
]
TEXTY = (".md", ".env", ".example", ".sh", ".yml", ".yaml", ".sql", ".txt", ".ini", ".cfg", ".conf", ".service", ".toml")
QUOTED_LIT = re.compile(r"(?i)[A-Z0-9_]*(PASSWORD|PASSWD|PWD|SECRET|TOKEN|API_KEY|APIKEY|AUTH_KEY)[A-Z0-9_]*['\"]?\s*[:=]\s*(['\"])([^'\"\s]{6,})")
PLACEHOLDER = re.compile(r"(?i)^(redacted|pass$|pw$|\$\{?|<|your|changeme|xxx|\*+|example|dummy|test|none|null|os\.|getenv|env|settings\.|config\.|self\.|args\.|\{|\[|password$|secret$|token$|str$|optional|required)")
RISKY_FILES = re.compile(r"(?i)(\.session$|\.session-journal$|cookies?\.json$|storage_state\.json$|\.env$|credentials\.json$|id_rsa$|\.pem$|\.key$|\.p12$|auth_state)")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("root"); ap.add_argument("--values", nargs="*", default=[]); ap.add_argument("--allow", nargs="*", default=[]); ap.add_argument("--allow-file")
    a = ap.parse_args()
    known, users = set(), set()
    for f in a.values:
        for line in open(f, encoding="utf-8", errors="replace"):
            u = re.match(r"(?i)\s*(?:[A-Z_]*USER(?:NAME)?|username)\s*[:=]\s*['\"]?([^\s'\"#]+)", line)
            if u:
                users.add(u.group(1))
            m = re.match(r"\s*[A-Za-z_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|_KEY|DSN|DATABASE_URL|_SID)[A-Za-z0-9_]*\s*=\s*['\"]?([^\s'\"#]+)", line, re.I) or re.match(r"(?i)\s*password\s*:\s*(\S+)", line)
            if m and len(m.group(1)) >= 6 and not re.fullmatch(r"[\d.:/]+|true|false|https?://\S+|/\S+|\d+", m.group(1)):
                known.add(m.group(1))
    weak = known & users          # a password equal to its username cannot be scrubbed: rotate it (G-51)
    known -= weak
    weak_hits = 0
    allowed = set()
    if a.allow_file:
        allowed = {l.strip() for l in open(a.allow_file, encoding="utf-8") if l.strip() and not l.startswith("#")}
    findings = 0
    for dp, dns, fns in os.walk(a.root):
        dns[:] = [d for d in dns if d not in SKIP_DIRS]
        for fn in fns:
            p = os.path.join(dp, fn); rel = os.path.relpath(p, a.root)
            if any(s in rel.replace("\\", "/") for s in a.allow):
                continue
            if RISKY_FILES.search(fn) and not fn.endswith(".example"):
                print(f"RISKY-FILE  {rel}"); findings += 1
            try:
                data = open(p, encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                continue
            for i, line in enumerate(data.splitlines(), 1):
                for kind, rx in PATTERNS:
                    if kind == "assignment" and not fn.endswith(TEXTY) and not fn.startswith(".env"):
                        rx = QUOTED_LIT      # in code only a quoted literal is a value; anything else is an expression
                    for m in rx.finditer(line):
                        val = m.groups()[-1] if m.groups() else m.group(0)
                        if kind in ("assignment", "dsn-with-password") and PLACEHOLDER.match(val):
                            continue
                        if f"{rel.replace(os.sep, '/')}:{i}" in allowed:
                            continue
                        print(f"{kind:18} {rel}:{i}"); findings += 1
                for v in known:
                    if v in line:
                        print(f"{'known-vault-value':18} {rel}:{i} (len {len(v)})"); findings += 1
                weak_hits += sum(1 for v in weak if v in line)
    if weak:
        print(f"WARNING: {len(weak)} password(s) equal their username; {weak_hits} line(s) mention them. Not scrubbable: rotate (G-51).")
    print(f"{findings} finding(s)"); sys.exit(1 if findings else 0)

if __name__ == "__main__":
    main()
