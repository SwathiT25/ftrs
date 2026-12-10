"""Every `svc.<name>` an api module reaches for must exist in the service module it points to.

The api modules are thin handlers over an application/infrastructure module (`from ... import service as svc`). A handler that called another
handler once pointed at a name that had moved out of the service module; nothing failed until that route was called. This reads the code, so it
needs no running service.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOTS = [Path(__file__).resolve().parents[2] / "src", Path(__file__).resolve().parents[3] / "fortress" / "src"]


def _top_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                names.add(sub.id)
            elif isinstance(sub, (ast.Import, ast.ImportFrom)):
                names.update((a.asname or a.name).split(".")[0] for a in sub.names)
    return names


def test_svc_names_exist() -> None:
    checked, problems = 0, []
    for root in ROOTS:
        for api_file in root.rglob("api/*.py"):
            text = api_file.read_text(encoding="utf-8")
            match = re.search(r"from (\S+) import (\w+) as svc", text)
            if not match:
                continue
            service_file = next((r / (match.group(1) + "." + match.group(2)).replace(".", "/") for r in ROOTS if (r / (match.group(1) + "." + match.group(2)).replace(".", "/")).with_suffix(".py").exists()), None)
            assert service_file is not None, f"{api_file}: service module not found"
            missing = sorted(set(re.findall(r"\bsvc\.(\w+)", text)) - _top_names(service_file.with_suffix(".py")))
            checked += 1
            if missing:
                problems.append(f"{api_file.name}: {missing}")
    assert checked >= 14, f"expected to check the split api modules, checked {checked}"
    assert not problems, problems
