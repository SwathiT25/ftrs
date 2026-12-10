"""The wiring and parity audit as tests: a dangling reference, an undocumented variable, a hard-coded foreign path, an unexpected change to a
ported file, or a live file silently left out fails the suite."""

import psycopg
import pytest

from gtm import wiring


def test_every_file_compiles_and_every_module_and_script_imports():
    assert wiring.check_compile() == []
    assert wiring.check_imports() == []


def test_every_subprocess_target_and_scheduled_command_exists():
    bad, seen = wiring.check_subprocess_targets()
    assert bad == [] and {"scripts/run_cycle.py", "scripts/classify_articles.py", "scripts/map_events.py", "scripts/build_metrics.py",
                          "analysis/stage2_qa.py"} <= set(seen)
    assert wiring.check_supervisor_jobs() == []


def test_every_environment_variable_the_code_reads_is_documented():
    assert wiring.check_env_documented() == []


def test_no_code_path_points_at_another_project():
    assert wiring.check_self_contained() == []


def test_ported_files_are_identical_to_the_live_pipeline_except_the_intended_changes():
    res = wiring.parity()
    if not res["live_present"]:
        pytest.skip("the live folder is not next to this one")
    assert wiring.parity_problems(res) == []
    assert len(res["identical"]) >= 90
    for rel, m in res["modified"].items():                         # an intended change stays small: a rewrite would need a new look
        assert m["added"] + m["removed"] <= 60, (rel, m)


def test_every_table_the_code_names_exists_in_the_live_schema(dsn):
    def connect():
        return psycopg.connect(dsn, connect_timeout=10, options="-c default_transaction_read_only=on")
    missing, info = wiring.check_tables(connect)
    if missing is None:
        pytest.skip(info)
    assert missing == [], info
