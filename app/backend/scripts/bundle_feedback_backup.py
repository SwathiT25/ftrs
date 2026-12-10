"""Bundle a feedback SQL dump with every screenshot it references into one zip.

    python backend/scripts/bundle_feedback_backup.py [--sql PATH] [--api URL]

Item screenshots (feedback_item_images) live on the server's disk, not in the
database, so they are fetched from the live API with the bootstrap admin in
backend/.env, falling back to any local copy. Inline data-URL screenshots in
app_feedback are decoded to files too, so the images can be opened directly.
"""
from __future__ import annotations

import argparse
import base64
import csv
import io
import json
import re
import sys
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKUP_DIR = REPO / "backups" / "feedback"

IMAGE_ROW = re.compile(
    r'^INSERT INTO public\."feedback_item_images" .*? VALUES \((\d+), (\d+), (\d+), '
    r"'((?:[^']|'')*)', '([^']+)'"
)
FEEDBACK_ID = re.compile(r'^INSERT INTO public\."app_feedback" [^\n]*? VALUES \((\d+),', re.MULTILINE)
DATA_URL = re.compile(r"data:image/([a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=]+)")


def read_env(path: Path) -> dict[str, str]:
    env = {}
    for line in path.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def login(api: str) -> str:
    env = read_env(REPO / "backend" / ".env")
    body = json.dumps({
        "username": env["AUTH_BOOTSTRAP_ADMIN_USERNAME"],
        "password": env["AUTH_BOOTSTRAP_ADMIN_PASSWORD"],
    }).encode()
    req = urllib.request.Request(f"{api}/api/auth/login", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)["access_token"]


def local_copy(item_id: str, stored: str) -> Path | None:
    roots = [REPO / "backend" / "data" / "feedback_uploads",
             REPO / "backend" / "feedback_backend" / "uploads" / "feedback"]
    for root in roots:
        p = root / item_id / stored
        if p.is_file():
            return p
    for p in BACKUP_DIR.glob(f"**/{stored}"):
        return p
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sql", type=Path, default=BACKUP_DIR / "feedback_all_tables.sql")
    ap.add_argument("--api", default="http://192.168.200.26:8300")
    args = ap.parse_args()

    lines = args.sql.read_text(encoding="utf-8").splitlines()
    images = [m.groups() for m in map(IMAGE_ROW.match, lines) if m]
    token = login(args.api)

    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    root = f"feedback_backup_{stamp}"
    out = BACKUP_DIR / f"{root}.zip"
    index = io.StringIO()
    w = csv.writer(index)
    w.writerow(["image_id", "item_id", "slot", "original_filename", "zip_path", "source"])
    missing = []

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.write(args.sql, f"{root}/{args.sql.name}")

        for image_id, item_id, slot, original, stored in images:
            original = original.replace("''", "'")
            arc = f"{root}/images/feedback_items/{item_id}/{stored}"
            data, source = None, ""
            req = urllib.request.Request(
                f"{args.api}/api/feedback/items/{item_id}/images/{slot}",
                headers={"Authorization": f"Bearer {token}"},
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    data, source = r.read(), "server"
            except Exception as exc:
                p = local_copy(item_id, stored)
                if p:
                    data, source = p.read_bytes(), f"local:{p.relative_to(REPO)}"
                else:
                    missing.append(f"{item_id}/{stored} ({exc})")
            if data is not None:
                z.writestr(arc, data)
                w.writerow([image_id, item_id, slot, original, arc[len(root) + 1:], source])

        # INSERTs span several lines when a text value contains newlines, so the
        # owning row is the nearest app_feedback INSERT before each data URL.
        text = "\n".join(lines)
        starts = [(m.start(), m.group(1)) for m in FEEDBACK_ID.finditer(text)]
        inline, seen = 0, {}
        for m in DATA_URL.finditer(text):
            owner = next((fid for pos, fid in reversed(starts) if pos < m.start()), "unknown")
            seen[owner] = seen.get(owner, 0) + 1
            ext = m.group(1).lower()
            ext = "jpg" if ext == "jpeg" else ext
            arc = f"images/app_feedback/{owner}_{seen[owner]}.{ext}"
            z.writestr(f"{root}/{arc}", base64.b64decode(m.group(2)))
            w.writerow(["", "", "", f"app_feedback id {owner}", arc, "inline base64"])
            inline += 1

        z.writestr(f"{root}/images/index.csv", index.getvalue())
        if missing:
            z.writestr(f"{root}/images/MISSING.txt",
                       "Referenced in feedback_item_images but not found on the server or locally:\n"
                       + "\n".join(missing) + "\n")

    print(f"wrote {out} ({out.stat().st_size / 1e6:.1f} MB)")
    print(f"item screenshots: {len(images) - len(missing)}/{len(images)}, inline screenshots: {inline}")
    for m in missing:
        print("MISSING", m)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
