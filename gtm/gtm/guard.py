"""Production guard.

The new pipeline shares its state (schema `tmc`, locks, watermarks) with the live one, so starting it by accident would let two schedulers
work on production. Anything that WRITES to production (the supervisor, `gtm acquire`, `gtm cycle`) refuses to run against the production
schema names unless GTM_PRODUCTION=1 is set (env or .env). Staging runs (a TMC_SCHEMA / GTM_RAW_SCHEMA that starts with tmc_stage_)
never need it. The flag is switched on only at cutover.
"""

from config.settings import get, get_bool, schema_name
from gtm.acquire import config as acq

PRODUCTION_TMC, PRODUCTION_RAW = "tmc", "raw"


def production_enabled():
    return get_bool("GTM_PRODUCTION", False)


def targets_production(tmc_schema=None, raw_schema=None):
    return (tmc_schema or schema_name()) == PRODUCTION_TMC or (raw_schema or acq.raw_schema()) == PRODUCTION_RAW


def require(action, tmc_schema=None, raw_schema=None):
    """raise unless `action` may write to the targets. Returns a short description of the targets."""
    t, r = tmc_schema or schema_name(), raw_schema or acq.raw_schema()
    if targets_production(t, r) and not production_enabled():
        raise PermissionError(
            f"{action}: refusing to write to production (tmc schema {t!r}, raw schema {r!r}) while GTM_PRODUCTION is not 1. "
            f"This folder is not the live pipeline yet. For a rehearsal set TMC_SCHEMA=tmc_stage_<name> and GTM_RAW_SCHEMA=tmc_stage_raw<name>; "
            f"to go live follow the cutover runbook, then set GTM_PRODUCTION=1.")
    return f"tmc={t} raw={r}"


def cycle_lock_file(tmc_schema=None):
    """the flock file that wraps a cycle: the historical path for production, one per staging schema otherwise"""
    t = tmc_schema or schema_name()
    return "/tmp/tmc_cycle.lock" if t == PRODUCTION_TMC else f"/tmp/tmc_cycle_{t}.lock"
