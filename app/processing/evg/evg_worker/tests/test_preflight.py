import importlib.util, pathlib, sys
import pytest
spec = importlib.util.spec_from_file_location("preflight_models", pathlib.Path(__file__).resolve().parents[2] / "preflight_models.py")
pm = importlib.util.module_from_spec(spec); spec.loader.exec_module(pm)

class R:
    def __init__(self, code): self.status_code = code

def patch(monkeypatch, health=200, embed=200):
    monkeypatch.setattr(pm.requests, "get", lambda *a, **k: R(health))
    monkeypatch.setattr(pm.requests, "post", lambda *a, **k: R(embed))

def test_ok(monkeypatch):
    patch(monkeypatch); assert pm.check_model_server("http://x", "k") is None

def test_missing_key_is_reported_before_any_call(monkeypatch):
    patch(monkeypatch); assert "MODEL_SERVER_KEY is not set" in pm.check_model_server("http://x", "")

@pytest.mark.parametrize("code", [401, 403])
def test_rejected_key_says_do_not_retry(monkeypatch, code):
    patch(monkeypatch, embed=code); assert "do not retry" in pm.check_model_server("http://x", "k")

def test_server_down(monkeypatch):
    def boom(*a, **k): raise pm.requests.ConnectionError()
    monkeypatch.setattr(pm.requests, "get", boom)
    assert "unreachable" in pm.check_model_server("http://x", "k")

def test_no_url(): assert "MODEL_SERVER_URL" in pm.check_model_server("", "k")
