"""Architecture boundaries, enforced from the source tree (no import-linter dependency needed).

* GeoInt core never imports a customer package (customers are found by name through the loader).
* A customer module imports GeoInt only through ``geoint.sdk``.
* The engines reach a customer's catalog only through the mosaic port facade.
"""
from __future__ import annotations

import ast
from pathlib import Path

import importlib
import os

ROOT = Path(__file__).resolve().parents[2]            # services/satellite_imagery_service/geoint
CORE = ROOT / "src" / "geoint"


def _customer_roots() -> list[Path]:
    """Source roots (``.../src``) of the customer packages named in GEOINT_BOUNDARY_CUSTOMERS (default fortress)."""
    roots = []
    for name in os.environ.get("GEOINT_BOUNDARY_CUSTOMERS", "fortress").split(","):
        try:
            roots.append(Path(importlib.import_module(name.strip()).__file__).resolve().parent.parent)
        except ImportError:
            pass
    return roots


CUSTOMERS = _customer_roots()


def _imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                yield node.lineno, a.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module


def _customer_packages() -> set[str]:
    names = {n.strip() for n in os.environ.get("GEOINT_BOUNDARY_CUSTOMERS", "fortress").split(",")}
    return names


def test_a_customer_exists_to_check():
    assert CUSTOMERS, "no customer package importable (put services/<customer>/src on PYTHONPATH)"


def test_core_never_imports_a_customer_package():
    names = _customer_packages()
    bad = [f"{p.relative_to(CORE)}:{ln} imports {mod}" for p in CORE.rglob("*.py") for ln, mod in _imports(p)
           if mod.split(".")[0] in names]
    assert not bad, bad


def test_customers_import_only_the_sdk():
    bad = []
    for c in CUSTOMERS:
        for p in c.rglob("*.py"):
            for ln, mod in _imports(p):
                if mod.split(".")[0] == "geoint" and not (mod == "geoint.sdk" or mod.startswith("geoint.sdk.")):
                    bad.append(f"{p.relative_to(c).as_posix()}:{ln} imports {mod}")
    assert not bad, bad


def test_engines_reach_the_catalog_only_through_the_port_facade():
    allowed = {"platform/mosaic_catalog.py"}
    bad = []
    for p in CORE.rglob("*.py"):
        rel = p.relative_to(CORE).as_posix()
        if rel in allowed:
            continue
        for ln, mod in _imports(p):
            if mod.endswith(".catalog") and "fortress" in mod:
                bad.append(f"{rel}:{ln} imports {mod}")
    assert not bad, bad


def _unresolved(root: Path) -> list[str]:
    """Every import in the tree — including ones inside functions and relative ones — must resolve to a real module/attribute
    (a moved file with a stale relative import only fails when that code path runs; this catches it up front)."""
    import importlib.util

    bad: list[str] = []
    pkg_root = root.parent
    for f in root.rglob("*.py"):
        parts = list(f.relative_to(pkg_root).with_suffix("").parts)
        pkg = parts[:-1]
        for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(n, ast.ImportFrom):
                if n.level:
                    base = pkg[: len(pkg) - (n.level - 1)] if n.level > 1 else pkg
                    name = ".".join(base + ([n.module] if n.module else []))
                else:
                    name = n.module or ""
                if not name:
                    continue
                try:
                    spec = importlib.util.find_spec(name)
                except (ImportError, ValueError):
                    spec = None
                if spec is None:
                    bad.append(f"{f.relative_to(pkg_root).as_posix()}:{n.lineno} cannot resolve {name}")
                    continue
                if spec.submodule_search_locations is None or n.names[0].name == "*":
                    mod = importlib.import_module(name)
                    bad += [f"{f.relative_to(pkg_root).as_posix()}:{n.lineno} {name} has no {a.name}" for a in n.names
                            if a.name != "*" and not hasattr(mod, a.name)]
    return bad


def test_every_import_in_customer_packages_resolves():
    packages = [p for c in CUSTOMERS for p in c.iterdir() if p.is_dir() and (p / "__init__.py").exists()]
    bad = [b for p in packages for b in _unresolved(p)]
    assert packages
    assert not bad, bad
