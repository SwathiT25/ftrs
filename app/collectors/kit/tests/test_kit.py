import io, json, os, sys, threading, time, urllib.request
from datetime import datetime, timezone
import pytest
from fortress_collect import config, schedule
from fortress_collect.ledger import Ledger
from fortress_collect.runner import LaneRunner, child_env
from fortress_collect.api import serve, metrics_text

PY = sys.executable

def write_cfg(tmp_path, feeds, mode="direct"):
    import yaml
    p = tmp_path / "feeds.yaml"
    p.write_text(yaml.safe_dump({"lane": "testlane", "write_mode": mode, "feeds": feeds}))
    return config.load(p)

def job(name, code, **kw):
    d = {"name": name, "kind": "job", "class": "http", "cmd": [PY, "-c", code], "schedule": "every:3600"}
    d.update(kw); return d

# ---------- schedules ----------
def test_schedule_every_and_jitter():
    s = schedule.parse("every:60~10")
    t = datetime(2026, 12, 1, tzinfo=timezone.utc)
    n = s.next_after(t)
    assert 60 <= (n - t).total_seconds() <= 70

def test_schedule_times_ist():
    s = schedule.parse("times:02:30,14:30@330")
    t = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)  # 05:30 IST
    assert s.next_after(t) == datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)  # 14:30 IST

@pytest.mark.parametrize("bad", ["every:0", "daily:25:00", "weekly:1", "times:"])
def test_schedule_rejects(bad):
    with pytest.raises(ValueError):
        schedule.parse(bad)

# ---------- config ----------
def test_config_rejects_unknown_keys_shell_strings_and_tor(tmp_path):
    with pytest.raises(config.ConfigError):
        write_cfg(tmp_path, [job("a", "pass", typo_key=1)])
    with pytest.raises(config.ConfigError):
        write_cfg(tmp_path, [dict(job("a", "pass"), cmd="python x.py")])
    with pytest.raises(config.ConfigError):
        write_cfg(tmp_path, [job("a", "pass", egress_profile="tor")])
    with pytest.raises(config.ConfigError):
        write_cfg(tmp_path, [{"name": "s", "kind": "service", "class": "stream", "cmd": [PY], "schedule": "every:5"}])

def test_write_mode_env_overrides_file(tmp_path, monkeypatch):
    monkeypatch.setenv("WRITE_MODE", "shadow")
    assert write_cfg(tmp_path, [job("a", "pass")]).write_mode == "shadow"

# ---------- child environment ----------
def test_child_env_is_clean_named_and_proxied(tmp_path, monkeypatch):
    (tmp_path / "news.env").write_text("DB_PASSWORD=s3cr3t-value\n# comment\n")
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    lane = write_cfg(tmp_path, [job("satp", "pass", secrets=["news.env"], egress_profile="vpn-commercial",
                                    env={"A": "1"}, mode_env={"shadow": {"DB_HOST": "shadow-pg"}})], mode="shadow")
    base = {"PATH": "/bin", "FC_API_TOKEN_FILE": "/run/secrets/api", "SOMETHING_SECRET": "x", "FC_EGRESS_HOST": "egress",
            "FC_NO_PROXY": "10.10.180.241"}
    env, vals = child_env(lane.feeds[0], lane.write_mode, 7, base=base)
    assert env["PGAPPNAME"] == "testlane.satp" and env["WRITE_MODE"] == "shadow" and env["FC_RUN_ID"] == "7"
    assert env["DB_PASSWORD"] == "s3cr3t-value" and env["DB_HOST"] == "shadow-pg" and env["A"] == "1"
    assert env["HTTPS_PROXY"] == "http://egress:3129" and "10.10.180.241" in env["NO_PROXY"]
    assert "FC_API_TOKEN_FILE" not in env and "SOMETHING_SECRET" not in env   # the kit's own env does not leak
    assert vals == ["s3cr3t-value"]

def test_env_alias_overrides_names_the_code_reads_with_hardcoded_defaults(tmp_path, monkeypatch):
    (tmp_path / "social.env").write_text("DB_HOST=db.lane\nDB_PORT=5432\n")
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    lane = write_cfg(tmp_path, [job("p", "pass", secrets=["social.env"], env={"PGHOST": "stale"},
                                    env_alias={"PGHOST": "DB_HOST", "PGPORT": "DB_PORT", "PGUSER": "DB_USER"},
                                    mode_env={"shadow": {"DB_HOST": "shadow-pg"}})], mode="shadow")
    env, _ = child_env(lane.feeds[0], lane.write_mode, base={"PATH": "/bin"})
    assert env["PGHOST"] == "shadow-pg" and env["PGPORT"] == "5432"   # follows the (mode-adjusted) source
    assert "PGUSER" not in env                                         # a missing source is not invented
    with pytest.raises(config.ConfigError):
        write_cfg(tmp_path, [job("q", "pass", env_alias={"PGHOST": 5})])


def test_missing_secret_fails_run_not_kit(tmp_path, monkeypatch):
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    lane = write_cfg(tmp_path, [job("a", "print('hi')", secrets=["absent.env"])])
    r = LaneRunner(lane, Ledger(str(tmp_path / "l.db")), out=io.StringIO())
    assert r._run_once(lane.feeds[0], "test") == "failed"
    assert "not found" in r.ledger.last("testlane.a")["error"]

# ---------- running ----------
def test_job_ok_output_redacted_and_appname(tmp_path, monkeypatch):
    (tmp_path / "s.env").write_text("TOKEN=abcd-1234-secret\n")
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    code = "import os;print('token is', os.environ['TOKEN']);print('app', os.environ['PGAPPNAME'])"
    lane = write_cfg(tmp_path, [job("a", code, secrets=["s.env"])])
    out = io.StringIO()
    r = LaneRunner(lane, Ledger(str(tmp_path / "l.db")), out=out)
    assert r._run_once(lane.feeds[0], "test") == "ok"
    text = out.getvalue()
    assert "abcd-1234-secret" not in text and "token is ***" in text and "app testlane.a" in text

def test_job_failure_keeps_tail(tmp_path):
    lane = write_cfg(tmp_path, [job("a", "import sys;print('boom');sys.exit(3)")])
    r = LaneRunner(lane, Ledger(str(tmp_path / "l.db")), out=io.StringIO())
    assert r._run_once(lane.feeds[0], "test") == "failed"
    last = r.ledger.last("testlane.a")
    assert last["exit_code"] == 3 and "boom" in last["error"]

def test_job_timeout_is_killed(tmp_path):
    lane = write_cfg(tmp_path, [job("a", "import time;time.sleep(30)", timeout_s=1)])
    r = LaneRunner(lane, Ledger(str(tmp_path / "l.db")), out=io.StringIO())
    t0 = time.time()
    assert r._run_once(lane.feeds[0], "test") == "timeout"
    assert time.time() - t0 < 15

def test_tick_schedule_pause_and_run_now(tmp_path):
    lane = write_cfg(tmp_path, [job("a", "print(1)")])
    led = Ledger(str(tmp_path / "l.db"))
    r = LaneRunner(lane, led, out=io.StringIO())
    r.tick(); r._threads["testlane.a"].join(10)
    assert led.last("testlane.a")["status"] == "ok"          # every: runs at start
    r.tick(); time.sleep(0.2)
    assert len(led.recent()) == 1                             # not due again for an hour
    led.set_control("testlane.a", paused=True, run_now=True)
    r.tick(); r._threads["testlane.a"].join(10)
    assert len(led.recent()) == 2 and led.recent()[0]["trigger"] == "manual"   # run-now wins over pause
    assert led.control("testlane.a") == (True, False)

def test_service_restarts_after_crash(tmp_path):
    lane = write_cfg(tmp_path, [{"name": "svc", "kind": "service", "class": "stream", "cmd": [PY, "-c", "import sys;sys.exit(1)"]}])
    r = LaneRunner(lane, Ledger(str(tmp_path / "l.db")), out=io.StringIO())
    r.start_services(); time.sleep(4.5); r.stop()
    assert r.restart_total.get("testlane.svc", 0) >= 1

def test_abandoned_runs_closed_on_restart(tmp_path):
    led = Ledger(str(tmp_path / "l.db")); led.start("x.y", "direct", "direct", "t")
    assert Ledger(str(tmp_path / "l.db")).last("x.y")["status"] == "abandoned"

# ---------- API ----------
def test_api_health_metrics_and_auth(tmp_path, monkeypatch):
    tok = tmp_path / "tok"; tok.write_text("t0ken-xyz")
    monkeypatch.setenv("FC_API_TOKEN_FILE", str(tok))
    lane = write_cfg(tmp_path, [job("a", "print(1)")])
    r = LaneRunner(lane, Ledger(str(tmp_path / "l.db")), out=io.StringIO())
    r._run_once(lane.feeds[0], "test")
    srv = serve(r, host="127.0.0.1", port=0); port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    h = json.load(urllib.request.urlopen(base + "/health"))
    assert h["feeds"]["testlane.a"] == "ok"
    m = urllib.request.urlopen(base + "/metrics").read().decode()
    assert 'fc_runs_total{feed="testlane.a",status="ok"} 1' in m and "fc_last_success_timestamp_seconds" in m
    req = urllib.request.Request(base + "/feeds/a/pause", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 401
    req.add_header("Authorization", "Bearer t0ken-xyz")
    assert urllib.request.urlopen(req).status == 202 and r.ledger.control("testlane.a")[0] is True
    srv.shutdown()

# ---------- shadow guard ----------
def test_shadow_refuses_sourced_env_file_with_prod_host(tmp_path, monkeypatch):
    # the GDELT case: the script sources $GDELT_PIPELINE_ENV after the kit's overrides, so its PGHOST would win
    (tmp_path / "news-db.env").write_text("PGPASSWORD=pw-value\n")
    (tmp_path / "gdelt.env").write_text("PGHOST=10.10.180.241\nPGPASSWORD=pw-value\n")
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    f = job("gdelt-hourly", "print('wrote')", secrets=["news-db.env"], env={"GDELT_PIPELINE_ENV": str(tmp_path / "gdelt.env")},
            mode_env={"shadow": {"PGHOST": "shadow-pg"}})
    lane = write_cfg(tmp_path, [f], mode="shadow")
    with pytest.raises(Exception) as e:
        child_env(lane.feeds[0], "shadow", base={"PATH": "/bin"})
    assert "PGHOST in file gdelt.env" in str(e.value) and "10.10.180.241" not in str(e.value) and "pw-value" not in str(e.value)
    r = LaneRunner(lane, Ledger(str(tmp_path / "l.db")), out=io.StringIO())
    assert r._run_once(lane.feeds[0], "test") == "failed"          # refused before the child starts
    assert "run refused" in r.ledger.last("testlane.gdelt-hourly")["error"]

def test_shadow_refuses_unoverridden_targets_and_allows_shadow_ones(tmp_path, monkeypatch):
    (tmp_path / "s.env").write_text("SATP_DB_DSN=postgresql://u:p@10.0.0.5:13355/news\nDB_HOST=10.0.0.5\n")
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    leaky = write_cfg(tmp_path, [job("satp", "pass", secrets=["s.env"], mode_env={"shadow": {"DB_HOST": "shadow-pg"}})], mode="shadow")
    with pytest.raises(Exception, match="SATP_DB_DSN in env"):
        child_env(leaky.feeds[0], "shadow", base={"PATH": "/bin"})
    ok = write_cfg(tmp_path, [job("satp", "pass", secrets=["s.env"], mode_env={"shadow": {
        "DB_HOST": "shadow-pg", "SATP_DB_DSN": "postgresql://shadow@shadow-pg:5432/shadow_news"}})], mode="shadow")
    env, _ = child_env(ok.feeds[0], "shadow", base={"PATH": "/bin"})
    assert env["DB_HOST"] == "shadow-pg"
    # direct mode is not checked: production targets are the point there
    direct = write_cfg(tmp_path, [job("satp", "pass", secrets=["s.env"])], mode="direct")
    child_env(direct.feeds[0], "direct", base={"PATH": "/bin"})

def test_shadow_guard_host_parsing():
    from fortress_collect.shadow_guard import _host
    assert _host("postgresql://u:p@shadow-pg:5432/x") == "shadow-pg"
    assert _host("host=shadow-pg port=5432 dbname=x") == "shadow-pg"
    assert _host("10.10.180.241:13355") == "10.10.180.241"
    assert _host("http://shadow-os:9200") == "shadow-os" and _host("") == ""

def test_feed_modes_disables_feed_outside_its_modes(tmp_path):
    lane = write_cfg(tmp_path, [job("sync", "pass", modes=["direct"]), job("b", "pass")], mode="shadow")
    assert [f.enabled for f in lane.feeds] == [False, True]
    assert write_cfg(tmp_path, [job("sync", "pass", modes=["direct"])], mode="direct").feeds[0].enabled
    with pytest.raises(config.ConfigError):
        write_cfg(tmp_path, [job("sync", "pass", modes=["prod"])])

def test_shadow_refuses_real_mail_and_sms(tmp_path, monkeypatch):
    (tmp_path / "p.env").write_text("ALERT_SMTP_HOST=smtp.example.org\nTWILIO_AUTH_TOKEN=tok-value\n")
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    bad = write_cfg(tmp_path, [job("ingestor", "pass", secrets=["p.env"])], mode="shadow")
    with pytest.raises(Exception) as e:
        child_env(bad.feeds[0], "shadow", base={"PATH": "/bin"})
    assert "ALERT_SMTP_HOST" in str(e.value) and "TWILIO_AUTH_TOKEN" in str(e.value) and "tok-value" not in str(e.value)
    ok = write_cfg(tmp_path, [job("ingestor", "pass", secrets=["p.env"],
                                  mode_env={"shadow": {"ALERT_SMTP_HOST": "shadow-mail", "TWILIO_AUTH_TOKEN": ""}})], mode="shadow")
    child_env(ok.feeds[0], "shadow", base={"PATH": "/bin"})

def test_secret_values_keep_inner_quotes(tmp_path, monkeypatch):
    from fortress_collect import secrets as sec
    (tmp_path / "d.env").write_text("A=\"quoted\"\nB='single'\nC=host=x options='-c search_path=raw'\nD=it's\n")
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    v = sec.load(["d.env"])
    assert v == {"A": "quoted", "B": "single", "C": "host=x options='-c search_path=raw'", "D": "it's"}

def test_pause_stops_a_running_service(tmp_path):
    lane = write_cfg(tmp_path, [{"name": "svc", "kind": "service", "class": "http", "cmd": [PY, "-c", "import time; time.sleep(60)"]}])
    r = LaneRunner(lane, Ledger(str(tmp_path / "l.db")), out=io.StringIO())
    f = lane.feeds[0]
    t = threading.Thread(target=r._service_thread, args=(f,), daemon=True); t.start()
    for _ in range(100):
        if r.running.get(f.key) is not None: break
        time.sleep(0.05)
    r.ledger.set_control(f.key, paused=True)
    assert r.stop_feed(f.key) is True
    for _ in range(100):
        if (r.ledger.last(f.key) or {}).get("status") == "stopped": break
        time.sleep(0.05)
    assert r.ledger.last(f.key)["status"] == "stopped"     # recorded as stopped, not failed
    time.sleep(0.5)
    assert r.running.get(f.key) is None                    # and not restarted while paused
    r.stop()

def test_open_web_profile_uses_news_port(tmp_path):
    lane = write_cfg(tmp_path, [job("gdelt", "pass", egress_profile="open-web")])
    env, _ = child_env(lane.feeds[0], "direct", base={"PATH": "/bin", "FC_EGRESS_HOST": "egress"})
    assert env["HTTPS_PROXY"] == env["http_proxy"] == "http://egress:3131"

# ---------- v2 landing ----------
def test_landing_mode_reuses_shadow_overrides_aimed_at_landing(tmp_path, monkeypatch):
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    f = job("gdelt-hourly", "print(1)", mode_env={"shadow": {"PGHOST": "shadow-pg", "PGDATABASE": "shadow_news",
                                                             "SMTP_HOST": "shadow-mail"}})
    lane = write_cfg(tmp_path, [f], mode="landing")
    env, _ = child_env(lane.feeds[0], "landing", run_id=42, base={"PATH": "/bin"})
    assert env["PGHOST"] == "landing-pg" and env["PGDATABASE"] == "landing_news" and env["SMTP_HOST"] == "shadow-mail"
    assert env["PGAPPNAME"] == "testlane.gdelt-hourly#42" and env["WRITE_MODE"] == "landing"

def test_landing_refuses_production_and_shadow_targets(tmp_path, monkeypatch):
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    for host in ("10.10.180.241", "shadow-pg"):
        f = job("x", "print(1)", mode_env={"landing": {"PGHOST": host}})
        lane = write_cfg(tmp_path, [f], mode="landing")
        with pytest.raises(Exception) as e:
            child_env(lane.feeds[0], "landing", base={"PATH": "/bin"})
        assert "PGHOST in env" in str(e.value) and host not in str(e.value)

def test_landing_secrets_win_over_passwordless_shadow_dsns(tmp_path, monkeypatch):
    (tmp_path / "db.env").write_text("SHAKTI_DB_URL=postgresql://collector_adsb:pw-value@landing-pg:5432/landing_flight\n")
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    f = job("ingestor", "print(1)", secrets=["db.env"],
            mode_env={"shadow": {"SHAKTI_DB_URL": "postgresql://collector_adsb@shadow-pg:5432/shadow_flight"}})
    lane = write_cfg(tmp_path, [f], mode="landing")
    env, _ = child_env(lane.feeds[0], "landing", base={"PATH": "/bin"})
    assert env["SHAKTI_DB_URL"] == "postgresql://collector_adsb:pw-value@landing-pg:5432/landing_flight"

def test_landing_entries_merge_over_derived_shadow_overrides(tmp_path, monkeypatch):
    monkeypatch.setenv("FC_SECRETS_DIR", str(tmp_path))
    f = job("g", "print(1)", mode_env={"shadow": {"PGHOST": "shadow-pg"}, "landing": {"GDELT_OPENSEARCH_STAGE": "0"}})
    lane = write_cfg(tmp_path, [f], mode="landing")
    env, _ = child_env(lane.feeds[0], "landing", base={"PATH": "/bin"})
    assert env["PGHOST"] == "landing-pg" and env["GDELT_OPENSEARCH_STAGE"] == "0"


# ---------- Q-X21 / G-61: an env file the feed sources cannot override the deployment ----------
def test_env_file_overlay_deployment_wins(tmp_path):
    src = tmp_path / "gdelt.env"
    src.write_text("# pipeline settings\nexport PGHOST=10.10.180.241\nPGPORT=13355\nOPENSEARCH_STAGE_NOTE=kept\nLOG_DIR=/x y\n")
    lane = write_cfg(tmp_path, [job("g", "pass", env={"GDELT_PIPELINE_ENV": str(src), "PGHOST": "landing-pg", "PGPORT": "5432"},
                                    env_file_overlay=["GDELT_PIPELINE_ENV"])])
    env, _ = child_env(lane.feeds[0], "direct", base={"PATH": "/bin", "FC_OVERLAY_DIR": str(tmp_path / "ov")})
    merged = open(env["GDELT_PIPELINE_ENV"]).read()
    assert env["GDELT_PIPELINE_ENV"] != str(src) and src.read_text().startswith("# pipeline")    # original untouched
    assert "export PGHOST=landing-pg" in merged and "PGPORT=5432" in merged
    assert "OPENSEARCH_STAGE_NOTE=kept" in merged and "LOG_DIR=/x y" in merged and "# pipeline settings" in merged
    assert "PATH=" not in merged   # inherited base env never written into the file


def test_env_file_overlay_quotes_values(tmp_path):
    src = tmp_path / "a.env"; src.write_text("PGPASSWORD=old\n")
    lane = write_cfg(tmp_path, [job("g", "pass", env={"F": str(src), "PGPASSWORD": "it's $x"}, env_file_overlay=["F"])])
    env, _ = child_env(lane.feeds[0], "direct", base={"FC_OVERLAY_DIR": str(tmp_path / "ov")})
    import subprocess
    import shutil
    out = subprocess.run([shutil.which("bash") or "bash", "-c", f"set -a; . '{env['F'].replace(chr(92), '/')}'; printf %s \"$PGPASSWORD\""], capture_output=True, text=True)
    assert out.stdout == "it's $x"


def test_env_file_overlay_rejects_bad_config(tmp_path):
    with pytest.raises(config.ConfigError):
        write_cfg(tmp_path, [job("g", "pass", env_file_overlay="GDELT_PIPELINE_ENV")])


# ---------- G-63 / Q-X19: a feed that falls back silently must not start without its database ----------
def test_requires_tcp_blocks_start_when_db_down(tmp_path):
    import socket as _s
    srv = _s.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(16); up_port = srv.getsockname()[1]
    dead = _s.socket(); dead.bind(("127.0.0.1", 0)); dead_port = dead.getsockname()[1]; dead.close()
    from fortress_collect.runner import unreachable
    assert unreachable(["H:P"], {"H": "127.0.0.1", "P": str(up_port)}) == []
    assert unreachable(["H:P"], {"H": "127.0.0.1", "P": str(dead_port)}, timeout=1) == [f"H=127.0.0.1:{dead_port}"]
    assert unreachable(["H:P"], {"P": "1"}, timeout=1) == ["H=(unset):1"]
    assert unreachable(["H:" + str(up_port)], {"H": "127.0.0.1"}) == []   # literal port
    assert unreachable([f"H:P={up_port}"], {"H": "127.0.0.1"}) == []      # default when the var is unset
    lane = write_cfg(tmp_path, [job("ks", "print('started')", env={"H": "127.0.0.1", "P": str(dead_port)}, requires_tcp=["H:P"])])
    led = Ledger(str(tmp_path / "l.db")); r = LaneRunner(lane, led, out=io.StringIO())
    assert r._run_once(lane.feeds[0], "manual") == "failed" and "unreachable" in r.out.getvalue()
    srv.close()


def test_requires_tcp_rejects_bad_spec(tmp_path):
    with pytest.raises(config.ConfigError):
        write_cfg(tmp_path, [job("g", "pass", requires_tcp=["POSTGRES_HOST"])])


# ---------- run-once (processing pipeline order, fail fast) ----------
def _runner(tmp_path, feeds, out=None):
    lane = write_cfg(tmp_path, feeds)
    return LaneRunner(lane, Ledger(str(tmp_path / "l.sqlite")), out=out or io.StringIO())

def test_run_once_runs_jobs_in_file_order_and_skips_services(tmp_path):
    marker = tmp_path / "order.txt"
    code = lambda n: f"open({str(marker)!r},'a').write('{n}\\n')"
    feeds = [job("a", code("a"), **{"class": "compute"}), {"name": "svc", "kind": "service", "class": "http", "cmd": [PY, "-c", "pass"]},
             job("b", code("b"))]
    res = _runner(tmp_path, feeds).run_once()
    assert res == [("a", "ok"), ("b", "ok")]
    assert marker.read_text().split() == ["a", "b"]

def test_run_once_stops_at_first_failure(tmp_path):
    r = _runner(tmp_path, [job("a", "raise SystemExit(3)"), job("b", "pass")])
    assert r.run_once() == [("a", "failed")]

def test_run_once_picks_feeds_and_rejects_unknown(tmp_path):
    r = _runner(tmp_path, [job("a", "pass"), job("b", "pass")])
    assert r.run_once(["b"]) == [("b", "ok")]
    with pytest.raises(ValueError):
        r.run_once(["nope"])

def test_run_once_records_ledger_trigger(tmp_path):
    r = _runner(tmp_path, [job("a", "pass")])
    r.run_once()
    row = r.ledger.recent(1)[0]
    assert row["feed"] == "testlane.a" and row["trigger"] == "once" and row["status"] == "ok"
