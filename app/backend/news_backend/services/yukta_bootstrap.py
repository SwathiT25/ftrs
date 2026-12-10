# """Make ``PYTHONPATH``/``YUKTA_ROOT`` (from the environment / .env) actually work.

# ``rag_pipeline_updated``'s five Yukta-backed factories each hardcode
# ``YUKTA_ROOT = Path("/data/keshav/yukta")`` as a class attribute and refuse to
# build unless that *exact* path string is already present in ``sys.path`` --
# there is no env var or constructor override for it in ``rag_pipeline_updated``
# itself (confirmed: identical hardcoded attribute in ``planner.py``,
# ``india_router.py``, ``query_resolver.py``, ``reasoning.py``, and
# ``specialist_reasoning.py``). That hardcoded path is only valid on the
# pipeline's original deployment host.

# Just adding a *different* path to ``sys.path`` does not satisfy those checks
# -- each factory compares against its own hardcoded default, not whatever is
# on ``sys.path``. This module fixes that at startup, without editing
# ``rag_pipeline_updated``'s source: it inserts the configured root(s) into
# ``sys.path`` (so ``import yukta`` can actually resolve) AND patches each
# factory class's ``YUKTA_ROOT`` attribute to match, so their internal guard
# checks the path we just inserted instead of the hardcoded default.

# Two env var names are honored, in this order:

# * ``PYTHONPATH`` -- the name the ops handoff ``.env`` actually uses. May
#   contain multiple ``os.pathsep``-separated entries, exactly like a normal
#   PYTHONPATH; every entry is added to ``sys.path``.
# * ``YUKTA_ROOT`` -- a single-path fallback, kept for a plain local checkout
#   that isn't going through a full PYTHONPATH.

# Whichever entry actually looks like a real yukta checkout (contains
# ``yukta/__init__.py``) is the one used to patch the factory classes; if none
# do, the first configured entry is used and a warning is logged.
# """

# from __future__ import annotations

# import importlib
# import logging
# import os
# import sys
# from pathlib import Path

# logger = logging.getLogger("backend.yukta_bootstrap")

# _DEFAULT_YUKTA_ROOT = "/data/keshav/yukta"

# # (module import path, factory class name) for every Yukta-backed factory.
# _FACTORY_LOCATIONS: tuple[tuple[str, str], ...] = (
#     ("rag_pipeline_updated.planner", "YuktaQueryPlannerFactory"),
#     ("rag_pipeline_updated.india_router", "YuktaIndiaRouterFactory"),
#     ("rag_pipeline_updated.query_resolver", "YuktaQueryResolverFactory"),
#     ("rag_pipeline_updated.reasoning", "YuktaReasoningAgentFactory"),
#     ("rag_pipeline_updated.specialist_reasoning", "YuktaSpecialistAgentFactory"),
# )

# _configured_root: Path | None = None


# def _looks_like_yukta_checkout(path: Path) -> bool:
#     return (path / "yukta" / "__init__.py").exists()


# def _candidate_paths() -> list[Path]:
#     raw_pythonpath = os.environ.get("PYTHONPATH")
#     if raw_pythonpath and raw_pythonpath.strip():
#         segments = [segment for segment in raw_pythonpath.split(os.pathsep) if segment.strip()]
#         if segments:
#             return [Path(segment) for segment in segments]
#     raw_yukta_root = os.environ.get("YUKTA_ROOT")
#     if raw_yukta_root and raw_yukta_root.strip():
#         return [Path(raw_yukta_root.strip())]
#     return [Path(_DEFAULT_YUKTA_ROOT)]


# def configure_yukta_root() -> Path:
#     """Point every Yukta factory at PYTHONPATH/YUKTA_ROOT from the environment.

#     Idempotent and cheap to call more than once (e.g. under --reload).
#     Importing each factory's module here is safe: none of them import the
#     actual ``yukta`` package at module load time, only lazily inside
#     ``.build()`` when a pipeline stage runs.
#     """
#     global _configured_root
#     candidates = _candidate_paths()

#     for candidate in candidates:
#         candidate_str = str(candidate)
#         if candidate_str not in sys.path:
#             sys.path.insert(0, candidate_str)

#     root = next((c for c in candidates if _looks_like_yukta_checkout(c)), candidates[0])

#     if not root.is_dir():
#         logger.warning(
#             "yukta root %s does not exist on disk -- every /api/chat call will fail "
#             "at whichever stage runs first",
#             root,
#         )
#     elif not _looks_like_yukta_checkout(root):
#         logger.warning(
#             "yukta root %s exists but has no yukta/__init__.py inside it -- "
#             "point PYTHONPATH/YUKTA_ROOT at the checkout's repo root, not the inner package dir",
#             root,
#         )

#     for module_name, class_name in _FACTORY_LOCATIONS:
#         module = importlib.import_module(module_name)
#         factory_class = getattr(module, class_name)
#         factory_class.YUKTA_ROOT = root

#     if _configured_root != root:
#         logger.info("yukta root configured: %s (candidates on sys.path: %s)", root, [str(c) for c in candidates])
#         _configured_root = root
#     return root


"""Make ``PYTHONPATH``/``YUKTA_ROOT`` (from the environment / .env) actually work.

``rag_pipeline_updated``'s six Yukta-backed factories each hardcode
``YUKTA_ROOT = Path("/data/keshav/yukta")`` as a class attribute and refuse to
build unless that *exact* path string is already present in ``sys.path`` --
there is no env var or constructor override for it in ``rag_pipeline_updated``
itself (confirmed: identical hardcoded attribute in ``planner.py``,
``india_router.py``, ``query_resolver.py``, ``reasoning.py``,
``specialist_reasoning.py``, and ``planner_v3.py``). That hardcoded path is
only valid on the pipeline's original deployment host.

T60: ``planner_v3.CompactQueryPlannerFactory`` (added by T47/T48) carries the
same hardcoded guard but was omitted from ``_FACTORY_LOCATIONS`` when it
landed. Bootstrap therefore reported success while leaving that one factory
pointed at the original host's path, so on any other host
``RAG_PLANNER_V3_ENABLED=true`` failed every plan with the factory's own
"Yukta must be supplied through PYTHONPATH=..." runtime error -- an error
that reads like a genuine missing-Yukta deployment problem but was really
missing registration here. This registry is the single place a new Yukta
factory must be added; see ``_patch_factory_roots`` for how a registration
mistake is now surfaced as a distinct, self-identifying bootstrap error.

Just adding a *different* path to ``sys.path`` does not satisfy those checks
-- each factory compares against its own hardcoded default, not whatever is
on ``sys.path``. This module fixes that at startup, without editing
``rag_pipeline_updated``'s source: it inserts the configured root(s) into
``sys.path`` (so ``import yukta`` can actually resolve) AND patches each
factory class's ``YUKTA_ROOT`` attribute to match, so their internal guard
checks the path we just inserted instead of the hardcoded default.

Two env var names are honored, in this order:

* ``PYTHONPATH`` -- the name the ops handoff ``.env`` actually uses. May
  contain multiple ``os.pathsep``-separated entries, exactly like a normal
  PYTHONPATH; every entry is added to ``sys.path``.
* ``YUKTA_ROOT`` -- a single-path fallback, kept for a plain local checkout
  that isn't going through a full PYTHONPATH.

Whichever entry actually looks like a real yukta checkout (contains
``yukta/__init__.py``) is the one used to patch the factory classes; if none
do, the first configured entry is used and a warning is logged.
"""

from __future__ import annotations

import importlib
import logging
import os
import re
import sys
from pathlib import Path

logger = logging.getLogger("backend.yukta_bootstrap")

_DEFAULT_YUKTA_ROOT = "/data/keshav/yukta"

# A bare Windows drive-letter path (e.g. "C:\Users\...") left in .env by a
# dev machine, then deployed to a POSIX server as-is. os.pathsep is ":" on
# POSIX, and a drive letter itself contains a ":", so naively splitting on
# os.pathsep corrupts "C:\foo\yukta" into ["C", "\foo\yukta"] -- silently,
# with no error, just a nonsense path. Detected explicitly so this fails
# loudly (via the existing "does not exist on disk" warning) instead of
# mysteriously.
_WINDOWS_DRIVE_PATH = re.compile(r"^[A-Za-z]:[\\/]")

# (module import path, factory class name) for every Yukta-backed factory.
# Every class here must own a ``YUKTA_ROOT`` attribute guard; anything that
# grows one and is not listed here silently keeps the original host's
# hardcoded path (T60).
_FACTORY_LOCATIONS: tuple[tuple[str, str], ...] = (
    ("rag_pipeline_updated.planner", "YuktaQueryPlannerFactory"),
    ("rag_pipeline_updated.india_router", "YuktaIndiaRouterFactory"),
    ("rag_pipeline_updated.query_resolver", "YuktaQueryResolverFactory"),
    ("rag_pipeline_updated.reasoning", "YuktaReasoningAgentFactory"),
    ("rag_pipeline_updated.specialist_reasoning", "YuktaSpecialistAgentFactory"),
    ("rag_pipeline_updated.planner_v3", "CompactQueryPlannerFactory"),
)

_configured_root: Path | None = None


class YuktaBootstrapError(RuntimeError):
    """Startup wiring in *this* module is broken -- a registered factory could
    not be imported or does not exist.

    Deliberately distinct from the ``RuntimeError`` each factory's own
    ``build()`` raises when Yukta genuinely is not on ``sys.path``: that one
    is a real deployment/environment problem and must keep reaching the
    caller unchanged, whereas this one always means ``_FACTORY_LOCATIONS``
    (or the module it names) is wrong. T60 existed because the two were
    indistinguishable in the logs.
    """


def _looks_like_yukta_checkout(path: Path) -> bool:
    return (path / "yukta" / "__init__.py").exists()


def _split_search_path(raw: str) -> list[str]:
    """Split a PYTHONPATH-style value, tolerant of a lone Windows drive path.

    A single value like ``C:\\Users\\me\\yukta`` must stay one segment even
    on a POSIX host, where ``os.pathsep`` is ``:`` and would otherwise slice
    it apart right after the drive letter.
    """
    if _WINDOWS_DRIVE_PATH.match(raw) and raw.count(":") == 1:
        return [raw]
    return [segment for segment in raw.split(os.pathsep) if segment.strip()]


def _patch_factory_roots(root: Path) -> tuple[str, ...]:
    """Point every registered factory class's ``YUKTA_ROOT`` at ``root``.

    Returns the ``module.Class`` names actually patched, so callers (and the
    T60 regression) can assert the registry was applied in full rather than
    trusting that ``configure_yukta_root`` returned without raising -- T60's
    exact failure mode was bootstrap "succeeding" while one factory silently
    kept the original host's hardcoded path.
    """
    patched: list[str] = []
    for module_name, class_name in _FACTORY_LOCATIONS:
        qualified = f"{module_name}.{class_name}"
        try:
            module = importlib.import_module(module_name)
            factory_class = getattr(module, class_name)
        except (ImportError, AttributeError) as exc:
            raise YuktaBootstrapError(
                f"yukta bootstrap could not resolve registered factory {qualified} "
                "-- this is a _FACTORY_LOCATIONS registration error in "
                "news_backend/services/yukta_bootstrap.py, NOT a missing-Yukta "
                "deployment problem"
            ) from exc
        factory_class.YUKTA_ROOT = root
        patched.append(qualified)
    return tuple(patched)


def _candidate_paths() -> list[Path]:
    raw_pythonpath = os.environ.get("PYTHONPATH")
    if raw_pythonpath and raw_pythonpath.strip():
        segments = _split_search_path(raw_pythonpath.strip())
        if segments:
            return [Path(segment) for segment in segments]
    raw_yukta_root = os.environ.get("YUKTA_ROOT")
    if raw_yukta_root and raw_yukta_root.strip():
        return [Path(raw_yukta_root.strip())]
    return [Path(_DEFAULT_YUKTA_ROOT)]


def configure_yukta_root() -> Path:
    """Point every Yukta factory at PYTHONPATH/YUKTA_ROOT from the environment.

    Idempotent and cheap to call more than once (e.g. under --reload).
    Importing each factory's module here is safe: none of them import the
    actual ``yukta`` package at module load time, only lazily inside
    ``.build()`` when a pipeline stage runs.
    """
    global _configured_root
    candidates = _candidate_paths()

    for candidate in candidates:
        candidate_str = str(candidate)
        if candidate_str not in sys.path:
            sys.path.insert(0, candidate_str)

    root = next((c for c in candidates if _looks_like_yukta_checkout(c)), candidates[0])

    if not root.is_dir():
        if os.name != "nt" and _WINDOWS_DRIVE_PATH.match(str(root)):
            logger.warning(
                "yukta root %s looks like a Windows path on a non-Windows host -- "
                "PYTHONPATH/YUKTA_ROOT in .env still has the value from a Windows dev "
                "machine; set it to yukta's real path on THIS host instead",
                root,
            )
        else:
            logger.warning(
                "yukta root %s does not exist on disk -- every /api/chat call will fail "
                "at whichever stage runs first",
                root,
            )
    elif not _looks_like_yukta_checkout(root):
        logger.warning(
            "yukta root %s exists but has no yukta/__init__.py inside it -- "
            "point PYTHONPATH/YUKTA_ROOT at the checkout's repo root, not the inner package dir",
            root,
        )

    patched = _patch_factory_roots(root)

    if _configured_root != root:
        logger.info(
            "yukta root configured: %s (candidates on sys.path: %s; factories patched: %s)",
            root,
            [str(c) for c in candidates],
            list(patched),
        )
        _configured_root = root
    return root
