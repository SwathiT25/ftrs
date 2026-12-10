"""GEOINT_ROLE: `web` starts no long job, `worker` and the default `all` start them (behaviour unchanged by default)."""
import asyncio
from types import SimpleNamespace

import pytest

from geoint.platform import roles


def test_role_parsing():
    assert roles.role({}) == "all" and roles.role({"GEOINT_ROLE": ""}) == "all"
    assert roles.role({"GEOINT_ROLE": " Web "}) == "web"
    with pytest.raises(ValueError):
        roles.role({"GEOINT_ROLE": "api"})


@pytest.mark.parametrize("value,jobs,api", [("all", True, True), ("web", False, True), ("worker", True, False)])
def test_what_each_role_does(value, jobs, api):
    env = {"GEOINT_ROLE": value}
    assert roles.runs_jobs(env) is jobs and roles.serves_api(env) is api


def _runtime(log):
    job = SimpleNamespace(name="j", start=lambda app: log.append("job-start") or "h", stop=None)
    manifest = SimpleNamespace(on_startup=[lambda: log.append("schema")], background_jobs=[job])
    return SimpleNamespace(active=True, manifest=manifest)


@pytest.mark.parametrize("value,expected", [("all", ["schema", "job-start"]), ("worker", ["schema", "job-start"]), ("web", ["schema"])])
def test_start_module_runs_jobs_only_for_all_and_worker(monkeypatch, value, expected):
    from geoint import main
    monkeypatch.setenv("GEOINT_ROLE", value)
    log: list = []
    asyncio.run(main._start_module(_runtime(log), app=None))
    assert log == expected                                   # the schema hook always runs; the long job only where it belongs
