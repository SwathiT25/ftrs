"""Unit preparation for T1 (no torch/transformers import, so a client-only server can use it).
prepare_units(text) -> (prepared_text, units): the pipeline's own deterministic splitter (config.PIPE/preprocess.py)."""
import sys, pathlib, importlib.util
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import config

_PRE = None


def _preprocess():
    global _PRE
    if _PRE is None:
        spec = importlib.util.spec_from_file_location("pipe_preprocess", config.PIPE / "preprocess.py")
        _PRE = importlib.util.module_from_spec(spec); spec.loader.exec_module(_PRE)
    return _PRE


def prepare_units(text):
    """load the pipeline's preprocess.py by path (it has no project imports) and return (prepared_text, units)"""
    t, units = _preprocess().prepare(text)
    return t, [u if isinstance(u, dict) else u.__dict__ for u in units]
