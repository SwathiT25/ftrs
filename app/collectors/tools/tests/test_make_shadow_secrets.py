import subprocess, sys
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1] / "make_shadow_secrets.py"
FAKE = "10.9.9.9"

def run(tmp_path, files):
    src, dst = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    for n, t in files.items():
        (src / n).write_text(t)
    r = subprocess.run([sys.executable, "-I", str(TOOL), str(src), str(dst)], capture_output=True, text=True)
    return r, dst

def test_rewrites_every_target_and_keeps_provider_keys(tmp_path):
    r, dst = run(tmp_path, {
        "social-db.env": f"DB_HOST={FAKE}\nDB_NAME=p\nDB_PASSWORD=pw1\nINSTAGRAM_DB_HOST={FAKE}\nINSTAGRAM_DB_PASSWORD=pw2\n"
                         f"PG_HOST={FAKE}\nPG_PASSWORD=pw3\nPOSTGRES_DSN=postgresql://u:pw@{FAKE}:1/s\nSMTP_HOST=smtp.x\nAPIFY_TOKEN=keep\n",
        "gdelt.env": f"PGHOST={FAKE}\nPGPASSWORD=pw4\nOPENSEARCH_URL=https://{FAKE}:9200\nOPENSEARCH_PASSWORD=pw5\n"
                     f"LOG_ARCHIVE_ENABLED=1\nAUDIT_DB_DSN=host={FAKE} password=pw6\n",
        "adsb-providers.env": f"TWILIO_AUTH_TOKEN=tw\nALERT_SMTP_HOST=smtp.x\nFORTRESS_PG_HOST={FAKE}\nFORTRESS_PG_PASSWORD=pw7\nFR24_API_TOKEN=keep2\n",
        "fc-api-token": "tok\n"})
    assert r.returncode == 0, r.stdout + r.stderr
    allout = "".join((dst / n).read_text() for n in ("social-db.env", "gdelt.shadow.env", "adsb-providers.env"))
    for secret in (FAKE, "pw1", "pw2", "pw3", "pw4", "pw5", "pw6", "pw7", "smtp.x", "TWILIO_AUTH_TOKEN=tw"):
        assert secret not in allout, secret
    assert "APIFY_TOKEN=keep" in allout and "FR24_API_TOKEN=keep2" in allout and "LOG_ARCHIVE_ENABLED=0" in allout
    assert "DB_NAME=shadow_social" in allout and "/shadow_flight" not in (dst / "social-db.env").read_text()
    assert (dst / "fc-api-token").read_text() == "tok\n"
    assert FAKE not in r.stdout and "pw" not in r.stdout          # values never printed

def test_keeps_libpq_options_so_search_path_survives(tmp_path):
    r, dst = run(tmp_path, {"satp.env": f"SATP_DB_DSN=postgresql://u:pw@{FAKE}:13355/n?options=-csearch_path%3Draw,public&connect_timeout=5\n"
                                          f"AUDIT_DB_DSN=host={FAKE} password=pw options='-csearch_path=raw'\n"})
    assert r.returncode == 0, r.stdout
    lines = (dst / "satp.env").read_text().splitlines()
    assert "SATP_DB_DSN=postgresql://collector_news@shadow-pg:5432/shadow_news?options=-csearch_path%3Draw,public" in lines
    assert "AUDIT_DB_DSN=host=shadow-pg port=5432 dbname=shadow_news user=collector_news options='-csearch_path=raw'" in lines
    assert not any(FAKE in l or "password=pw" in l or ":pw@" in l for l in lines)
