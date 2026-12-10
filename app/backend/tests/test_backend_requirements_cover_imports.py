"""Every third-party module a backend imports must be in requirements.txt.

PR #23 imported `phonenumbers` (socialmon Truecaller) without adding it: unified_api imports every child app at start-up,
so one missing package takes the whole platform down, not just the page that uses it.
"""
import ast
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
# import name -> requirements.txt name, where they differ
DIST = {"dotenv": "python-dotenv", "jwt": "pyjwt", "psycopg2": "psycopg2-binary", "yaml": "pyyaml", "PIL": "pillow",
        "sklearn": "scikit-learn", "dateutil": "python-dateutil", "bs4": "beautifulsoup4", "docx": "python-docx",
        "multipart": "python-multipart", "jose": "python-jose", "pptx": "python-pptx", "Levenshtein": "levenshtein",
        "google": "protobuf", "opentelemetry": "opentelemetry-api", "attr": "attrs", "cv2": "opencv-python-headless",
        "magic": "python-magic", "fitz": "pymupdf"}
CHECKED = ("socialmon_backend", "newsmon_backend", "evg_backend")


def _requirements() -> set[str]:
    names = set()
    for line in (BACKEND / "requirements.txt").read_text().splitlines():
        line = line.split("#")[0].strip()
        if line:
            names.add(line.split("==")[0].split("[")[0].split(">=")[0].strip().lower().replace("_", "-"))
    return names


def test_new_backends_import_only_listed_packages():
    reqs, local = _requirements(), {p.name for p in BACKEND.iterdir() if p.is_dir() or p.suffix == ".py"}
    local |= {p.stem for p in BACKEND.glob("*.py")}
    missing = set()
    for pkg in CHECKED:
        for f in (BACKEND / pkg).rglob("*.py"):
            for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                       [node.module] if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 else []
                for m in mods:
                    top = m.split(".")[0]
                    if top in sys.stdlib_module_names or top in local:
                        continue
                    if DIST.get(top, top).lower().replace("_", "-") not in reqs:
                        missing.add(f"{top} ({f.relative_to(BACKEND)})")
    assert not missing, f"imported but not in requirements.txt: {sorted(missing)}"
