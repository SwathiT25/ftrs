"""Repoint every database setting in the COPY of the live social folder to OUR landing DB.
Reads the landing lane credentials from secrets-landing/social-db.env. Prints key names and counts only, never values.
usage: python3 repoint_env.py <copy root> <social-db.env>"""
import glob
import re
import sys

root, lane_file = sys.argv[1], sys.argv[2]
lane = {}
for l in open(lane_file):
    if "=" in l:
        k, v = l.rstrip("\r\n").split("=", 1)
        lane[k] = v
u, p, n = lane["DB_USER"], lane["DB_PASSWORD"], lane["DB_NAME"]
want = {"HOST": "landing-pg", "PORT": "5432", "NAME": n, "DBNAME": n, "DATABASE": n, "DB": n,
        "USER": u, "USERNAME": u, "PASSWORD": p, "PASS": p}
pat = re.compile(r"^(\s*(?:export\s+)?)((?:[A-Z0-9_]*_)?(?:DB|PG|POSTGRES|POSTGRESQL|DATABASE)_?"
                 r"(HOST|PORT|NAME|DBNAME|DATABASE|DB|USER|USERNAME|PASSWORD|PASS))(\s*=\s*)(.*)$")
dsn = re.compile(r"postgres(?:ql)?://[^\s\"']+")
files = set(glob.glob(f"{root}/**/.env", recursive=True) + glob.glob(f"{root}/**/*.env", recursive=True) + glob.glob(f"{root}/**/.env.*", recursive=True))
changed, keys, urls = 0, set(), 0
for f in files:
    lines = open(f, encoding="utf-8", errors="ignore").read().split("\n")
    out = []
    for line in lines:
        m = pat.match(line)
        if m and m.group(5).strip():
            new = f"{m.group(1)}{m.group(2)}{m.group(4)}{want[m.group(3)]}"
            if new != line:
                changed += 1
                keys.add(m.group(2))
            line = new
        if dsn.search(line) and "landing-pg" not in line:
            line = dsn.sub(f"postgresql://{u}:{p}@landing-pg:5432/{n}", line)
            urls += 1
        out.append(line)
    open(f, "w", encoding="utf-8").write("\n".join(out))
print("env files:", len(files), "lines changed:", changed, "DSNs:", urls)
print("keys:", sorted(keys))
