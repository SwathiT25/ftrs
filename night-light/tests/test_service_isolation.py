"""Each service must run with ONLY its own folder (+ shared/): every project module it imports (also lazily, inside functions) must exist inside that service.

The backend holds the whole application, so a module that exists there but is missing from the crawler / preprocessing folder is a wiring bug: that service would crash with
ImportError on the server, which has no copy of the other folders. Third-party packages are not checked here (their pins are in each requirements.txt).
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BACKEND_ROOTS = [ROOT / "backend" / "service", ROOT / "backend" / "tools", ROOT / "backend" / "download"]


def _roots(service: str) -> list[Path]:
    s = ROOT / service
    return [s / "service", s / "tools", s / "download", s, ROOT / "shared"]


def _find(mod: str, roots: list[Path], here: Path) -> bool:
    parts = mod.split(".")
    for r in [here] + roots:
        p = r.joinpath(*parts)
        if p.with_suffix(".py").is_file() or (p / "__init__.py").is_file() or p.is_dir():
            return True
    return False


def _imports(py: Path):
    tree = ast.parse(py.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                yield a.name, 0, []
        elif isinstance(n, ast.ImportFrom):
            yield (n.module or ""), n.level, [a.name for a in n.names]


# Imports that are present in the code but never executed by that service (lazy imports inside functions only the backend calls). Each entry: (file, imported module).
KNOWN_UNUSED = {
    # the crawler carries the unchanged auto_pipeline.py, whose original run_daily_cycle (night_store step) it overrides with the download-only cycle: never executed there
    ("crawler/service/jpss_live/auto_pipeline.py", "jpss_live.fotress_store.index"),
    ("crawler/service/jpss_live/auto_pipeline.py", "jpss_live.fotress_store.sync"),
    ("preprocessing/service/jpss_live/fotress_store/index.py", "jpss_live.fotress_store.db"),   # lazy, inside index.main() (a command-line entry the services never call)
}


def _candidates(py: Path, own: list[Path], mod: str, level: int, names: list[str]) -> list[str]:
    if level:
        base = py.parent
        for _ in range(level - 1):
            base = base.parent
        root = next(r for r in own if r in base.parents or r == base)
        pkg = ".".join(base.relative_to(root).parts)
        full = ".".join(x for x in (pkg, mod) if x)
    else:
        full = mod
    return [c for c in [full] + [f"{full}.{n}" if full else n for n in names] if c]


@pytest.mark.parametrize("service", ["crawler", "preprocessing"])
def test_service_imports_resolve_inside_the_service(service):
    own = _roots(service)
    problems = []
    for py in sorted((ROOT / service).rglob("*.py")):
        if "tests" in py.parts or "__pycache__" in py.parts:
            continue
        for mod, level, names in _imports(py):
            for c in _candidates(py, own, mod, level, names):
                if _find(c, own, py.parent) or not _find(c, BACKEND_ROOTS, py.parent):
                    continue                                   # found here, or not a project module at all (third party / attribute)
                if (str(py.relative_to(ROOT)), c) in KNOWN_UNUSED:
                    continue
                problems.append(f"{py.relative_to(ROOT)} imports {c}, which this service does not carry")
    assert not problems, "\n".join(sorted(set(problems)))


def test_preprocessing_api_shim_is_a_verbatim_copy_of_the_backend_function():
    def fn_source(path: Path) -> str:
        src = path.read_text(encoding="utf-8")
        node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "_extract_clusters_from_tif")
        return ast.get_source_segment(src, node)
    assert fn_source(ROOT / "preprocessing/service/jpss_live/api.py") == fn_source(ROOT / "backend/service/jpss_live/api.py")


def test_copied_application_files_are_identical_to_the_backend_originals():
    """Feature code must not drift between the services: every file copied into crawler / preprocessing equals the backend's copy (except the one documented shim)."""
    shim = ROOT / "preprocessing/service/jpss_live/api.py"
    drift = []
    for service in ("crawler", "preprocessing"):
        for sub in ("service", "tools", "download"):
            base = ROOT / service / sub
            if not base.is_dir():
                continue
            for f in base.rglob("*.py"):
                if f == shim or "__pycache__" in f.parts:
                    continue
                twin = ROOT / "backend" / sub / f.relative_to(base)
                if twin.is_file() and twin.read_bytes() != f.read_bytes():
                    drift.append(str(f.relative_to(ROOT)))
    assert not drift, drift


def test_generated_cycles_are_up_to_date():
    import subprocess
    import sys
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "generate_cycles.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("path, added", [
    ("crawler/crawler_service/cycle.py", 8),
    ("preprocessing/preprocessing_service/cycle.py", 40),
])
def test_cycle_bodies_are_the_original_text_with_only_a_few_documented_additions(path, added):
    """Every line of the generated cycle (after the import header) is a line of the original run_daily_cycle, except the small hand-off blocks the generator adds."""
    original = {ln.strip() for ln in (ROOT / "backend/service/jpss_live/auto_pipeline.py").read_text(encoding="utf-8").splitlines()}
    body = (ROOT / path).read_text(encoding="utf-8").split("class ", 1)[1].splitlines()[1:]
    extra = [ln.strip() for ln in body if ln.strip() and ln.strip() not in original]
    assert len(extra) <= added, "\n".join(extra)
