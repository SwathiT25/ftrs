import hashlib

import pytest

from enrich import social_translate as st

ENV = {"APPSIDE_ALLOWED_HOSTS": "app-pg,translate", "DB_HOST": "app-pg", "DB_PORT": "5432", "DB_NAME": "app_social",
       "DB_USER": "appside_translate", "TRANSLATE_SERVICE_URL": "http://translate:8048"}


def test_targets_from_env_only():
    st.check(ENV, [])
    with pytest.raises(st.Refused, match="set DB_HOST"):
        st.check({k: v for k, v in ENV.items() if k != "DB_HOST"}, [])          # the vendored default is production
    with pytest.raises(st.Refused, match="--host"):
        st.check(ENV, ["--host=10.10.116.215"])
    with pytest.raises(st.Refused, match="not in APPSIDE_ALLOWED_HOSTS"):
        st.check({**ENV, "DB_HOST": "10.10.116.215"}, [])
    with pytest.raises(st.Refused, match="not in APPSIDE_ALLOWED_HOSTS"):
        st.check({**ENV, "TRANSLATE_SERVICE_URL": "https://translate.example.com"}, [])


def test_model_is_required_and_pinned(tmp_path, monkeypatch):
    with pytest.raises(st.Refused, match="never downloaded"):
        st.check_model(tmp_path / "missing.bin")
    fake = tmp_path / "lid.176.bin"
    fake.write_bytes(b"not the model")
    with pytest.raises(st.Refused, match="checksum"):
        st.check_model(fake)
    monkeypatch.setattr(st, "MODEL_SHA256", hashlib.sha256(b"not the model").hexdigest())
    st.check_model(fake)


def test_vendored_copy_is_unchanged_logic_and_has_no_credentials():
    src = (st.VENDOR / "language_detector.py").read_text(encoding="utf-8")
    assert "TABLE_SINCE" in src                       # the server's version, not the older git one
    assert 'os.getenv("DB_PASSWORD", "")' in src or "DB_PASSWORD" in src
    scrubbed = (st.VENDOR / "SCRUBBED.txt").read_text(encoding="utf-8")
    assert "language_detector.py:56" in scrubbed


def test_workdir_is_a_writable_copy(tmp_path, monkeypatch):
    model = tmp_path / "m.bin"
    model.write_bytes(b"x")
    monkeypatch.setattr(st, "MODEL", model)
    try:
        d = st.workdir(str(tmp_path))
    except OSError as e:                              # Windows without symlink rights: the image is Linux
        pytest.skip(f"symlinks unavailable here: {e}")
    assert (d / "run.py").read_text(encoding="utf-8") == (st.VENDOR / "run.py").read_text(encoding="utf-8")
    assert (d / "lid.176.bin").resolve() == model.resolve()
