#!/usr/bin/env python3
"""Build the production hand-off files that must NOT go into git. Run on the CURRENT server:

    python3 deploy/make_prod_zip.py --root ~/fortress-v2 --out ~/fortress-v2/_move/prod-handoff [--host-ip 192.168.200.15]
                                    [--no-profiles] [--gtm-cache]

Writes (all mode 600, in a mode-700 folder; PLAIN zips - anyone who can read them reads every password and login):
  fortress-prod-handoff-<date>.zip       fortress.env (every settings file, host/root placeholders), nas.env, the small login
                                         sessions (Telegram, X, Instagram), PROD_DEPLOY.md, README_FIRST.txt, SHA256SUMS
  fortress-browser-profiles-<date>.zip   (optional, several GB) the Chrome profiles the browser crawlers stay logged in with,
                                         without cache folders. Copied while the crawlers run: if a login is refused on the new
                                         server, log in there again.
  fortress-gtm-bge-m3-<date>.tar         (--gtm-cache) GTM's offline model cache (assets/hf_cache, ~2 GB; no secrets)
Prints file names, sizes and counts only. Never prints a value. Nothing is deleted or changed on this server.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tarfile
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
SOC = "social-live-copy/social_media"
SMALL_SESSIONS = [f"{SOC}/telegram/session.session", f"{SOC}/x-crawler/config/sessions", f"{SOC}/x-crawler/config/storage_state.json",
                  f"{SOC}/instagram/data/sessions"]
PROFILES = [f"{SOC}/snapchat/profiles", f"{SOC}/pinterest/profiles", f"{SOC}/whatsapp/chrome_profile", f"{SOC}/BaiduVideo/data/browser_profile",
            f"{SOC}/element/kashmirfight/element_profile", f"{SOC}/tiktok_fallback/data/browser_profile", f"{SOC}/facebook_fallback/auth/profile"]
CACHE_DIRS = {"Cache", "Code Cache", "GPUCache", "GrShaderCache", "ShaderCache", "DawnCache", "CacheStorage", "ScriptCache", "Crashpad",
              "component_crx_cache", "BrowserMetrics", "OptGuideOnDeviceModel", "optimization_guide_model_store", "Safe Browsing",
              "WidevineCdm", "extensions_crx_cache", "GraphiteDawnCache", "Media Cache", "blob_storage", "VideoDecodeStats"}
SKIP_FILES = ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile", "LOCK")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def add_tree(z, root, rel, arc_prefix="", skip_cache=False, counter=None):
    p = os.path.join(root, rel)
    if not os.path.exists(p):
        print(f"  (not found, skipped: {rel})")
        return
    items = []
    if os.path.isfile(p):
        items = [(p, rel)]
    else:
        for d, dirs, files in os.walk(p):
            if skip_cache:
                dirs[:] = [x for x in dirs if x not in CACHE_DIRS]
            for f in files:
                fp = os.path.join(d, f)
                if skip_cache and f in SKIP_FILES:
                    continue
                items.append((fp, os.path.relpath(fp, root)))
    for fp, arc in items:
        if os.path.islink(fp) or not os.path.isfile(fp):
            continue
        try:
            z.write(fp, arc_prefix + arc)
            if counter is not None:
                counter[0] += 1
        except (PermissionError, FileNotFoundError, OSError) as e:      # a file that vanished or is unreadable while crawlers run
            print(f"  skipped {arc}: {type(e).__name__}")


def nas_env(tmpdir):
    """Rebuild nas.env (what make_nas_volume.py reads) from the two CIFS docker volumes of this server. Nothing printed."""
    kv, shares = {}, {}
    for vol, key in (("fc-nas-medsat-ro", "main"), ("fc-nas2-medsat-ro", "nets2")):
        try:
            o = json.loads(subprocess.run(["docker", "volume", "inspect", vol], capture_output=True, text=True, check=True).stdout)[0]["Options"]
        except Exception:
            continue
        m = re.match(r"//([^/]+)/([^/]+)/?(.*)$", o.get("device", ""))
        opts = dict(x.split("=", 1) for x in o.get("o", "").split(",") if "=" in x)
        if m and opts.get("username") and opts.get("password"):
            shares[key] = (m.group(1), m.group(2), m.group(3), opts["username"], opts["password"])
    if "main" not in shares:
        return None
    host, share, sub, user, pw = shares["main"]
    kv = {"NAS_HOST": host, "NAS_SHARE": share, "NAS_SUBDIR": sub, "NAS_USER": user, "NAS_PASSWORD": pw}
    body = "# NAS read-only account for deploy/../make_nas_volume.py <nas.env> fc-nas-medsat-ro  (second share: see PROD_DEPLOY.md)\n"
    body += "".join(f"{k}={v}\n" for k, v in kv.items())
    if "nets2" in shares and shares["nets2"][3:] == shares["main"][3:]:
        body += f"# Night Light share: make_nas_volume.py <nas.env> fc-nas2-medsat-ro {shares['nets2'][1]} {shares['nets2'][2]}\n"
    p = os.path.join(tmpdir, "nas.env")
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(body)
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--host-ip", default="")
    ap.add_argument("--no-profiles", action="store_true")
    ap.add_argument("--gtm-cache", action="store_true")
    ap.add_argument("--snapshot", default="", help="the git snapshot built by export_repo.py (a git repo): the ORIGINALS of the crawler .json config "
                                                   "files that git holds redacted or ignores (accounts, api ids, config.json) go into the zip")
    a = ap.parse_args()
    root = os.path.realpath(os.path.expanduser(a.root))
    out = os.path.realpath(os.path.expanduser(a.out))
    os.umask(0o077)
    os.makedirs(out, mode=0o700, exist_ok=True)
    os.chmod(out, 0o700)
    ip = a.host_ip or subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()[0]
    day = datetime.date.today().strftime("%Y%m%d")
    results = []
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        os.chmod(tmp, 0o700)
        env_path = os.path.join(tmp, "fortress.env")
        print(f"1. settings files (host {ip} becomes @@HOST_IP@@) ...")
        r = subprocess.run([sys.executable, os.path.join(HERE, "env_collect.py"), "--root", root, "--out", env_path, "--host-ip", ip],
                           capture_output=True, text=True)
        lines = r.stdout.splitlines()
        print("\n".join(l for l in lines if "keys" in l or "wrote" in l or "WARNING" in l or "skip" in l)[:6000])
        if r.returncode:
            sys.exit("env_collect failed: " + r.stderr[-300:])
        print("2. NAS read-only account ...")
        nas = nas_env(tmp)
        print("   nas.env: " + ("written (from the CIFS volume options of this server)" if nas else "NOT available - create it by hand (PROD_DEPLOY.md)"))

        main_zip = os.path.join(out, f"fortress-prod-handoff-{day}.zip")
        print(f"3. {os.path.basename(main_zip)} ...")
        cnt = [0]
        with zipfile.ZipFile(main_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.write(env_path, "handoff/fortress.env")
            if nas:
                z.write(nas, "handoff/nas.env")
            md = os.path.join(root, "teamrepo/deploy/PROD_DEPLOY.md")
            if os.path.exists(md):
                z.write(md, "handoff/PROD_DEPLOY.md")
            for rel in SMALL_SESSIONS:
                add_tree(z, root, rel, "handoff/sessions/", counter=cnt)
            ov = 0
            if a.snapshot and os.path.isdir(a.snapshot):
                sys.path.insert(0, HERE)
                import export_repo as er
                rels = set(er.scrubbed_overlay(root, a.snapshot)) | set(er.ignored_config_overlay(root, a.snapshot))
                for rel in sorted(rels):
                    if rel.endswith(".json") and os.path.isfile(os.path.join(root, rel)):
                        add_tree(z, root, rel, "handoff/sessions/", counter=cnt)
                        ov += 1
            print(f"   {ov} original crawler config .json files (accounts, api ids, config.json) added; the new server copies them over the git versions")
            z.writestr("handoff/README_FIRST.txt",
                       "Fortress production hand-off (secrets inside - keep this file private, delete it after the install).\n\n"
                       "1. Clone the git repo as <FORTRESS_ROOT>/teamrepo and read teamrepo/deploy/PROD_DEPLOY.md (a copy is in this zip).\n"
                       "2. unzip this file somewhere private, edit the first two lines of handoff/fortress.env (FORTRESS_ROOT=, HOST_IP=).\n"
                       "3. python3 teamrepo/deploy/env_split.py --in handoff/fortress.env      (writes every settings file, mode 600)\n"
                       "4. cp -a handoff/sessions/. <FORTRESS_ROOT>/                             (Telegram / X / Instagram logins)\n"
                       "5. handoff/nas.env is only for make_nas_volume.py. Then follow PROD_DEPLOY.md from 'images'.\n")
        results.append(main_zip)
        print(f"   {cnt[0]} session files")

        if not a.no_profiles:
            pz = os.path.join(out, f"fortress-browser-profiles-{day}.zip")
            print(f"4. {os.path.basename(pz)} (browser logins, caches left out; this takes a while) ...")
            n = [0]
            with zipfile.ZipFile(pz, "w", zipfile.ZIP_DEFLATED, compresslevel=1, allowZip64=True) as z:
                for rel in PROFILES:
                    add_tree(z, root, rel, "", skip_cache=True, counter=n)
            print(f"   {n[0]} files")
            results.append(pz)
        if a.gtm_cache:
            tp = os.path.join(out, f"fortress-gtm-bge-m3-{day}.tar")
            src = os.path.join(root, "GDELT_Topic_Metrics_Pipeline/assets/hf_cache")
            print(f"5. {os.path.basename(tp)} ...")
            with tarfile.open(tp, "w") as t:
                t.add(src, arcname="GDELT_Topic_Metrics_Pipeline/assets/hf_cache")
            results.append(tp)

    sums = []
    for p in results:
        os.chmod(p, 0o600)
        try:
            if p.endswith(".zip"):
                with zipfile.ZipFile(p) as z:
                    bad = z.testzip()
                    assert bad is None, bad
        except Exception as e:
            sys.exit(f"{p}: integrity check FAILED: {e}")
        sums.append(f"{sha256(p)}  {os.path.basename(p)}")
        print(f"OK  {p}  {os.path.getsize(p) / 1048576:.1f} MB  (mode 600, zip test passed)")
    sp = os.path.join(out, f"SHA256SUMS-{day}")
    with open(sp, "w") as fh:
        fh.write("\n".join(sums) + "\n")
    print(f"checksums: {sp}")


if __name__ == "__main__":
    main()
