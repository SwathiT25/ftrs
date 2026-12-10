#!/usr/bin/env python3
"""Build a CLEAN, one-commit-ready copy of the stack for a NEW git repo (the production hand-off).

    python3 deploy/export_repo.py --root /home/pazil/fortress-v2 --out /home/pazil/fortress-v2/_export/Crawler_Preprocessing
    python3 deploy/export_repo.py --root ... --out ... --dry-run          # only count and list, copy nothing

What goes in
  * teamrepo: every tracked file plus every new (untracked, not ignored) file of the working tree, MINUS tracked files the
    current .gitignore now excludes (user feedback exports, backups, ...). Deleted files are not copied.
  * external/<name>/: the CODE (never data, logs, sessions, profiles, caches, env files) of the sibling folders the stack mounts
    from outside the repo: social-live-copy, news-live-copy, nightlight, weather, tiles. They are picked by an allow-list of file
    types, a deny-list of folder and file names, and per-file size caps (see SIBLINGS and the constants below).
  * GDELT_Topic_Metrics_Pipeline is NOT copied: teamrepo/processing/gtm is the same code (deploy/siblings.sh rebuilds the folder).
What never goes in: .env files, *.pw, sessions, cookies, browser profiles, sqlite/db files, keys, logs, data. A manifest
(path, bytes) is written next to --out for review. Prints names, counts and sizes only, never file contents.
"""
import argparse
import fnmatch
import os
import re
import shutil
import subprocess
import sys

MAX_FILE = 25 * 1024 * 1024            # nothing bigger than this goes in (reported)
SIB_CAP_TEXT = 1 * 1024 * 1024         # .json/.csv/.txt/.xml in a sibling folder: bigger ones are data, not config
SIB_CAP_OTHER = 5 * 1024 * 1024
ALWAYS_SKIP_DIRS = {".git", ".claude", ".pair", ".qwen", ".playwright-mcp", "node_modules", "__pycache__", ".pytest_cache",
                    ".venv", "venv", ".venv-kit", ".mypy_cache", ".ruff_cache", "_export", "_move"}
ENV_OK = (".example", ".template", ".sample", ".fortress")     # .env.example, backend/.env.template, vendor/.../.env.fortress
SECRET_NAME_RE = re.compile(r"(^|[._-])(token|tokens|credentials?|secrets?|cookies?|storage_state|session)([._-]|$)", re.I)
CODE_EXT = {".py", ".sh", ".md", ".rst", ".example", ".template", ".sample", ".conf", ".j2", ".tpl"}
SIB_DENY_DIRS = {"logs", "log", "data", "output", "outputs", "out", "downloads", "download", "cache", ".cache", "tmp", "temp",
                 "backup", "backups", "profiles", "profile", "sessions", "session", "browser_profile", "chrome_profile",
                 "auth", "hf_cache", "models", "store", "articles", "raw", "raw_inc", "inbox", "bt_env", "vendor",
                 "dist", "build", "coverage", "reports", "state", "screenshots", "media", "venv", "wheels", "site-packages",
                 "assets_raw", "shots_final", "samples", "fixtures_big", "old", "archive", "chunks", "checkpoints", "weights"}
# GeoInt / Night Light / weather are plain source trees whose package folders are called models, store, storage, data ...:
# for them only runtime-output names are denied
MIN_DENY_DIRS = {"logs", "log", "tmp", "temp", "cache", ".cache", "hf_cache", "backup", "backups", "sessions", "browser_profile",
                 "chrome_profile", "profiles", "shots_final"}
SIB_ALLOW_EXT = {".py", ".sh", ".yml", ".yaml", ".toml", ".cfg", ".ini", ".txt", ".md", ".rst", ".sql", ".js", ".mjs", ".cjs",
                 ".jsx", ".ts", ".tsx", ".css", ".scss", ".html", ".json", ".csv", ".xml", ".conf", ".lock", ".j2", ".tpl",
                 ".svg", ".png", ".ico", ".gif", ".jpg", ".jpeg", ".woff", ".woff2", ".ttf", ".pbf", ".example", ".template",
                 ".sample", ".mjs", ".gitignore", ".dockerignore", ".proto", ".env.example"}
SIB_ALLOW_NAMES = {"Dockerfile", "Makefile", "Procfile", "LICENSE", "requirements.txt", ".gitignore", ".dockerignore", "UPSTREAM_COMMIT",
                   "package-lock.json", "yarn.lock", "pnpm-lock.yaml"}
SIB_SKIP_GLOBS = ["*.bak*", "*.orig*", "*.rej", "*.pyc", "*.log", "*.sqlite*", "*.db", "*.session", "*.pem", "*.key", "*.p12",
                  "*.pfx", "*.pkl", "*.pickle", "*.npy", "*.npz", "*.parquet", "*.safetensors", "*.onnx", "*.pt", "*.bin",
                  "*.zip", "*.tar*", "*.gz", "*.xlsx", "*.mp4", "*.pw", ".env", ".env.*", "*.env", "*.env.*", "nohup.out"]

# (folder under --root, destination under external/, extra rules)
SIBLINGS = [
    ("social-live-copy/social_media", "social-live-copy/social_media", {}),
    ("news-live-copy", "news-live-copy", {"deny_drop": {"vendor"}}),     # factcheck_scrape/vendor holds small vendored scrapers (+ node_modules, skipped)
    ("nightlight/nightlight_satellite", "nightlight/nightlight_satellite", {"cap_other": 2 * 1024 * 1024, "deny": "min"}),
    ("weather", "weather", {"git": True, "deny": "min"}),
    ("geoint", "geoint", {"cap_img": 4 * 1024 * 1024, "deny": "min"}),      # Kavin-kavi/Fotress_SICD @ 6f1f606 (UPSTREAM_COMMIT), copied as-is
    ("tiles", "tiles", {"only": ["config.json", "styles", "fonts", "files"], "allow_big": True}),
]


UNREADABLE = []        # files this user may not read (e.g. mode 600 owned by a container user): reported, never worked around


SECRET_KEY_RE = re.compile(r"(PASS|PWD|SECRET|TOKEN|API_?KEY|DSN|CREDENTIAL|SALT|PRIVATE|AUTH)", re.I)
CRED_URL_RE = re.compile(r"://[^/@\s]+:[^/@\s]+@")


def known_secret_values(root):
    """Values of secret-named settings (and URLs that carry a login) in the REAL env files of this server. Used only to scrub
    the snapshot; never printed. All-lowercase words, plain numbers and paths are left alone (they are not secrets and
    scrubbing them would damage code)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import env_collect as ec
    vals = set()
    for d, dirs, names in os.walk(root):
        dirs[:] = [x for x in dirs if x not in ec.SKIP_DIRS]
        for n in names:
            p = os.path.join(d, n)
            if not (ec.wanted(n, d) and os.path.isfile(p) and not os.path.islink(p) and os.access(p, os.R_OK)):
                continue
            for line in open(p, encoding="utf-8", errors="replace"):
                m = ec.KEY_RE.match(line.strip())
                if not m:
                    continue
                k, v = m.group(1), m.group(2).strip().strip("\"'")
                if len(v) < 8 or v.startswith("/") or re.fullmatch(r"[a-z]+", v) or re.fullmatch(r"[\d.:/,-]+", v):
                    continue
                cred_url = bool(CRED_URL_RE.search(v))
                if ("/" in v or k.upper().endswith(("_PATH", "_DIR", "_FILE", "_URL", "_HOST", "_ROOT"))) and not cred_url:
                    continue                      # paths and plain addresses are configuration, not secrets (FC_SECRETS_PATH=../secrets-landing)
                if SECRET_KEY_RE.search(k) or cred_url:
                    vals.add(v)
    return vals


def scrub_tree(out, values):
    """Replace every known secret value inside the copied files by <redacted>; returns {relative path: replacements}."""
    if not values:
        return {}
    pat = re.compile("|".join(re.escape(v) for v in sorted(values, key=len, reverse=True)))
    hit = {}
    for d, _, names in os.walk(out):
        for n in names:
            p = os.path.join(d, n)
            try:
                raw = open(p, "rb").read()
                t = raw.decode("utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            t2, k = pat.subn("<redacted>", t)
            if k:
                open(p, "w", encoding="utf-8", newline="").write(t2)
                hit[os.path.relpath(p, out)] = k
    return hit


PLACEHOLDER_RE = re.compile(r"(?i)change|example|your|xxx|placeholder|secret|redact|\*{3}|token|key|^pass(word)?$|^user|^test|^admin|^local")
# user:PASSWORD@host in a connection string; the password may not contain code characters ($ { } ( ) [ ] quotes), so
# f-strings, templates and `password=self.password` never match
DSN_PW_RE = re.compile(r"(://[A-Za-z0-9._-]+:)([A-Za-z0-9@#%^&*_+=!~-]{6,})(@[A-Za-z0-9._-]+)")
# "Password: xxx" inside a comment line only (SQL --, shell #, C //)
PW_COMMENT_RE = re.compile(r"^(\s*(?:--|#|//|\*)[^\n]*?\bpassword\s*:\s*)([A-Za-z0-9@#%^&*_+=!~-]{6,})(?=\s|$)", re.I | re.M)


# "api_hash": "…", "TOKEN": "…", "password": "…", "api_id": 123456 in JSON config files (value kept only if it is obviously a placeholder)
JSON_SECRET_RE = re.compile(r'("(?:api_?hash|api_?id|api_?key|token|[a-z_]*password|passwd|secret|[a-z_]*secret|bearer|cookie)"\s*:\s*)(?:"(?!<redacted>|\s*"|[^"]{0,7}")[^"\n]{8,}"|\d{6,})', re.I)


def scrub_patterns(out):
    """Second line of defence for logins that are not in any env file of this server (e.g. production DB logins written in SQL
    comments or DSNs inside crawler code): redact user:PASSWORD@ and 'Password: x' unless the value looks like a placeholder."""
    def fix(m):
        return m.group(0) if PLACEHOLDER_RE.search(m.group(2)) else m.group(1) + "<redacted>" + (m.group(3) if m.lastindex >= 3 else "")
    hit = {}
    for d, _, names in os.walk(out):
        for n in names:
            p = os.path.join(d, n)
            rel = os.path.relpath(p, out)
            if re.search(r"(^|/)(tests?|__tests__|i18n|locales)/", rel) or n.startswith("test_"):
                continue                       # fixtures and UI placeholder strings are fake on purpose
            try:
                t = open(p, "rb").read().decode("utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            t2 = PW_COMMENT_RE.sub(fix, DSN_PW_RE.sub(fix, t))
            if n.endswith(".json") and rel.startswith("external/"):      # crawler config files; elsewhere JSON holds UI strings
                t2 = JSON_SECRET_RE.sub(lambda m: m.group(1) + '"<redacted>"', t2)
            if t2 != t:
                open(p, "w", encoding="utf-8", newline="").write(t2)
                hit[os.path.relpath(p, out)] = sum(1 for a, b in zip(t.split("\n"), t2.split("\n")) if a != b)
    return hit


def scrubbed_overlay(root, out):
    """Files under external/ whose content in the snapshot differs from the live source (i.e. a scrub replaced something).
    Returns source paths relative to root. make_prod_zip.py puts the ORIGINALS of the .json ones in the private zip so the new
    server can put them back after `siblings.sh sync`."""
    res = []
    for src, dst, _extra in SIBLINGS:
        base = os.path.join(out, "external", dst)
        for d, _, names in os.walk(base):
            for n in names:
                p = os.path.join(d, n)
                rel = os.path.relpath(p, base)
                sp = os.path.join(root, src, rel)
                try:
                    if os.path.isfile(sp) and os.access(sp, os.R_OK):
                        a, b = open(sp, "rb").read(), open(p, "rb").read()
                        if a != b and b"<redacted>" in b:           # changed by a scrub (not a file a running crawler rewrote since)
                            res.append(os.path.join(src, rel))
                except OSError:
                    pass
    return sorted(res)


NEUTRAL_GITIGNORE = "# upstream ignore rules dropped in the production hand-off export: they hid real source folders (e.g. reports/).\n# Secrets and runtime data are kept out by the root .gitignore and by deploy/export_repo.py.\n"
SOURCE_TREES = ("geoint", "nightlight/nightlight_satellite", "weather", "tiles")      # plain source trees: no data-heavy crawler output


def neutralize_nested_gitignores(out):
    """Overwrite (not delete) the upstream .gitignore files of the plain source trees with a note, so git sees all their source."""
    n = 0
    for dst in SOURCE_TREES:
        for d, _, names in os.walk(os.path.join(out, "external", dst)):
            for name in names:
                if name == ".gitignore":
                    open(os.path.join(d, name), "w").write(NEUTRAL_GITIGNORE)
                    n += 1
    return n


def ignored_config_overlay(root, out):
    """Crawler config files that the crawlers' own .gitignore keeps out of git on purpose (config.json holds logins): returns their
    live source paths relative to root, for the private zip. Needs a git repo in `out` (the snapshot after `git init`)."""
    r = subprocess.run(["git", "ls-files", "-z", "-o", "-i", "--exclude-standard"], cwd=out, capture_output=True)
    res = []
    for raw in r.stdout.split(b"\0"):
        rel = raw.decode("utf-8", "surrogateescape")
        if not rel.startswith("external/"):
            continue
        base = os.path.basename(rel)
        if base in ("config.json", "facebook_profile.json") or "/config/" in rel:
            for src, dst, _extra in SIBLINGS:
                pre = "external/" + dst + "/"
                if rel.startswith(pre):
                    sp = os.path.join(src, rel[len(pre):])
                    if os.path.isfile(os.path.join(root, sp)) and os.access(os.path.join(root, sp), os.R_OK):
                        res.append(sp)
    return sorted(set(res))


def sh(cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True).stdout


def is_env_secret(name):
    if name.endswith(".pw"):
        return True
    if name == ".env" or name.startswith(".env.") or name.endswith(".env") or ".env." in name:
        return not name.endswith(ENV_OK)
    return False


def team_files(repo):
    listed = sh(["git", "ls-files", "-z", "-c", "-o", "--exclude-standard"], repo).split(b"\0")
    ignored_tracked = set(sh(["git", "ls-files", "-z", "-c", "-i", "--exclude-standard"], repo).split(b"\0"))
    out, skipped = [], {"tracked-but-now-ignored": 0, "missing": 0, "secret-name": 0, "too-big": 0, "skip-dir": 0}
    for raw in listed:
        if not raw:
            continue
        rel = raw.decode("utf-8", "surrogateescape")
        if raw in ignored_tracked:
            skipped["tracked-but-now-ignored"] += 1
            continue
        parts = rel.split("/")
        if any(p in ALWAYS_SKIP_DIRS for p in parts[:-1]):
            skipped["skip-dir"] += 1
            continue
        p = os.path.join(repo, rel)
        if not os.path.isfile(p):
            skipped["missing"] += 1
            continue
        if not os.access(p, os.R_OK):
            UNREADABLE.append("teamrepo/" + rel)
            skipped["missing"] += 1
            continue
        if is_env_secret(parts[-1]):
            skipped["secret-name"] += 1
            continue
        if os.path.getsize(p) > MAX_FILE:
            skipped["too-big"] += 1
            print(f"  TOO BIG, left out: {rel} ({os.path.getsize(p) >> 20} MB)")
            continue
        out.append((rel, p))
    return out, skipped


def sibling_files(root, src, extra):
    base = os.path.join(root, src)
    out, skipped = [], {}
    deny = MIN_DENY_DIRS if extra.get("deny") == "min" else (SIB_DENY_DIRS - extra.get("deny_drop", set()))

    def skip(why):
        skipped[why] = skipped.get(why, 0) + 1

    if not os.path.isdir(base):
        print(f"  (missing sibling folder, skipped: {src})")
        return out, skipped
    if extra.get("git"):
        names = [n.decode() for n in sh(["git", "ls-files", "-z"], base).split(b"\0") if n]
        walk = [(n, os.path.join(base, n)) for n in names]
    else:
        walk = []
        only = extra.get("only")
        for d, dirs, files in os.walk(base):
            rel_d = os.path.relpath(d, base)
            dirs[:] = sorted(x for x in dirs if x not in ALWAYS_SKIP_DIRS and not (not extra.get("allow_big") and x in deny)
                             and not x.startswith(("browser_profile", "chrome_profile", "_before", "_prod", "_new", "debug")))
            for f in sorted(files):
                rel = f if rel_d == "." else os.path.join(rel_d, f)
                if only and rel.split(os.sep)[0] not in only:
                    skip("not-in-only-list")
                    continue
                walk.append((rel, os.path.join(d, f)))
    for rel, p in walk:
        name = os.path.basename(rel)
        parts = rel.split("/")
        if not os.path.isfile(p) or os.path.islink(p):
            skip("missing-or-link")
            continue
        if not os.access(p, os.R_OK):
            UNREADABLE.append(os.path.join(src, rel))
            skip("unreadable")
            continue
        if any(x in ALWAYS_SKIP_DIRS for x in parts[:-1]):
            skip("skip-dir")
            continue
        if extra.get("git") is None and not extra.get("allow_big") and any(x in deny for x in parts[:-1]):
            skip("deny-dir")
            continue
        if is_env_secret(name) or any(fnmatch.fnmatch(name, g) for g in SIB_SKIP_GLOBS) and not name.endswith(ENV_OK):
            skip("secret-or-binary-name")
            continue
        ext = os.path.splitext(name)[1].lower()
        if SECRET_NAME_RE.search(name) and ext not in CODE_EXT:
            skip("secret-looking-name")
            continue
        if name not in SIB_ALLOW_NAMES and ext not in SIB_ALLOW_EXT:
            skip("file-type")
            continue
        size = os.path.getsize(p)
        cap = SIB_CAP_TEXT if ext in {".json", ".csv", ".txt", ".xml"} and name != "requirements.txt" else extra.get("cap_other", SIB_CAP_OTHER)
        if name in {"package-lock.json", "yarn.lock", "pnpm-lock.yaml"}:
            cap = SIB_CAP_OTHER                                  # lock files are big but needed for `npm ci`
        if ext in {".png", ".jpg", ".jpeg", ".gif"}:
            cap = extra.get("cap_img", 512 * 1024)          # screenshots are runtime output; real UI images are small
        if extra.get("allow_big"):
            cap = MAX_FILE
        if size > cap:
            skip("over-size-cap")
            continue
        out.append((rel, p))
    return out, skipped


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True, help="folder holding teamrepo/, social-live-copy/, ... (e.g. ~/fortress-v2)")
    ap.add_argument("--out", required=True, help="empty folder to build the snapshot in (must not exist or be empty)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--scrub-only", action="store_true", help="do not copy: only re-run the scrubs on an existing snapshot in --out")
    a = ap.parse_args()
    root = os.path.realpath(os.path.expanduser(a.root))
    out = os.path.realpath(os.path.expanduser(a.out))
    repo = os.path.join(root, "teamrepo")
    if a.scrub_only:
        for fn, label in ((lambda: scrub_tree(out, known_secret_values(root)), "known values"), (lambda: scrub_patterns(out), "login patterns")):
            hit = fn()
            print(f"scrub ({label}): {len(hit)} file(s)")
            for rel, k in sorted(hit.items()):
                print(f"  {k:3d}  {rel}")
        print(f"nested .gitignore files neutralized: {neutralize_nested_gitignores(out)}")
        ov = scrubbed_overlay(root, out)
        open(out + ".scrubbed.txt", "w").write("\n".join(ov) + "\n")
        print(f"external files that differ from the live source (scrubbed): {len(ov)} -> {out}.scrubbed.txt")
        return
    if os.path.exists(out) and os.listdir(out) and not a.dry_run:
        sys.exit(f"{out} is not empty - refusing to mix a new snapshot into an old one")

    plan = []          # (section, dest rel path, source path)
    print("teamrepo ...")
    files, sk = team_files(repo)
    plan += [("teamrepo", r, p) for r, p in files]
    print(f"  {len(files)} files; left out: " + ", ".join(f"{k}={v}" for k, v in sk.items() if v))
    for src, dst, extra in SIBLINGS:
        print(f"external/{dst} <- {src} ...")
        files, sk = sibling_files(root, src, extra)
        plan += [(f"external/{dst}", os.path.join("external", dst, r), p) for r, p in files]
        print(f"  {len(files)} files; left out: " + ", ".join(f"{k}={v}" for k, v in sorted(sk.items())))

    total = {}
    for sec, rel, p in plan:
        total[sec] = total.get(sec, 0) + os.path.getsize(p)
    print("\nsize per section (MB):")
    for sec, n in total.items():
        print(f"  {sec:50s} {n / 1048576:8.1f}")
    print(f"  {'TOTAL':50s} {sum(total.values()) / 1048576:8.1f}   ({len(plan)} files)")
    if UNREADABLE:
        print("\nNOT READABLE by this user, left out (copy them on the old server with sudo, see PROD_DEPLOY.md):")
        for u in UNREADABLE:
            print("  " + u)
    print("\n10 largest:")
    for sec, rel, p in sorted(plan, key=lambda t: -os.path.getsize(t[2]))[:10]:
        print(f"  {os.path.getsize(p) / 1048576:7.1f} MB  {rel}")
    if a.dry_run:
        return
    seen = set()
    for sec, rel, p in plan:
        if rel in seen:
            sys.exit(f"duplicate destination {rel}")
        seen.add(rel)
        d = os.path.join(out, rel)
        os.makedirs(os.path.dirname(d), exist_ok=True)
        shutil.copy2(p, d)
        os.chmod(d, (os.stat(d).st_mode & 0o755) | 0o644)     # no group/other write, never 600 (a checkout must be readable)
    vals = known_secret_values(root)
    hit = scrub_tree(out, vals)
    print(f"\nscrub: {len(vals)} known secret values checked; replaced in {len(hit)} file(s) (counts, never values):")
    for rel, k in sorted(hit.items()):
        print(f"  {k:3d}  {rel}")
    hit2 = scrub_patterns(out)
    print(f"scrub (login patterns user:PASS@ and 'Password: x'): {len(hit2)} file(s)")
    for rel, k in sorted(hit2.items()):
        print(f"  {k:3d}  {rel}")
    print(f"nested .gitignore files neutralized: {neutralize_nested_gitignores(out)}")
    ov = scrubbed_overlay(root, out)
    open(out + ".scrubbed.txt", "w").write("\n".join(ov) + "\n")
    print(f"external files that differ from the live source (scrubbed): {len(ov)} -> {out}.scrubbed.txt")
    man = out + ".manifest.tsv"
    with open(man, "w") as fh:
        for sec, rel, p in sorted(plan, key=lambda t: t[1]):
            fh.write(f"{rel}\t{os.path.getsize(p)}\n")
    print(f"\ncopied {len(plan)} files to {out}\nmanifest: {man}")


if __name__ == "__main__":
    sys.exit(main())
