"""
create_zip.py — Packages sm/ into sm_automation_framework.zip
Run from INSIDE the sm/ folder:
    python create_zip.py
"""

import zipfile
from pathlib import Path
from datetime import datetime

SCRIPT_DIR = Path(__file__).resolve().parent
OUTPUT_ZIP = SCRIPT_DIR / "sm_automation_framework.zip"

EXCLUDE_DIRS = {
    "__pycache__", ".git", ".idea", ".vscode",
    "node_modules", ".mypy_cache", ".pytest_cache",
}
EXCLUDE_EXTS = {".pyc", ".pyo", ".pyd", ".DS_Store"}
EXCLUDE_FILES = {"sm_automation_framework.zip"}


def should_exclude(path: Path) -> bool:
    for part in path.parts:
        if part in EXCLUDE_DIRS:
            return True
    if path.name in EXCLUDE_FILES:
        return True
    if path.suffix in EXCLUDE_EXTS:
        return True
    # Skip empty output/log folders (contents generated at runtime)
    return False


def create_zip() -> None:
    start   = datetime.now()
    count   = 0

    print(f"Packaging : {SCRIPT_DIR}")
    print(f"Output    : {OUTPUT_ZIP}\n")

    with zipfile.ZipFile(OUTPUT_ZIP, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for abs_path in sorted(SCRIPT_DIR.rglob("*")):
            if abs_path.is_dir():
                continue
            rel = abs_path.relative_to(SCRIPT_DIR.parent)
            if should_exclude(rel):
                continue
            zf.write(abs_path, arcname=str(rel))
            print(f"  + {rel}")
            count += 1

    elapsed = (datetime.now() - start).total_seconds()
    size_kb = OUTPUT_ZIP.stat().st_size / 1024
    print(f"\n✓ Done — {count} files | {size_kb:.1f} KB | {elapsed:.2f}s")
    print(f"  Archive: {OUTPUT_ZIP}")


if __name__ == "__main__":
    create_zip()
