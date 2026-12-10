"""Wiring + parity audit (`gtm wiring`, `gtm parity`). Static checks: nothing is run, nothing is written.

wiring  every module imports; every script loads; every subprocess target in run_cycle and the supervisor exists; every scheduled command's
        file exists and is executable; every env var the code reads is documented; no hard-coded path to another project; every
        `{schema}.<table>` the code names exists in the live database (when reachable).
parity  every file this folder shares with the live pipeline is hashed against it: IDENTICAL, or MODIFIED (and then it must be on the list of
        intended changes below, with what changed), or MISSING (and then it must be on the list of files deliberately not ported).
"""

import difflib
import hashlib
import importlib
import importlib.util
import re
import stat
from pathlib import Path

from config.settings import ROOT

LIVE = ROOT.parent / "Topic_mod_clasf_metics_Pipeline"
CODE_DIRS = ("config", "tmc", "scripts", "analysis", "gtm")

# files that differ from the live pipeline ON PURPOSE, and what the difference is (S1-S5b)
INTENDED_CHANGES = {
    "config/settings.py": "added reload_env() and advisory_lock()",
    "scripts/monitor_pipeline.py": "re-reads .env every pass; gtm health checks; alert command",
    "scripts/run_cycle.py": "advisory lock key derived from the schema (identical for production)",
    "scripts/build_metrics.py": "advisory lock key derived from the schema (identical for production)",
    "scripts/relabel_gate.py": "advisory lock key derived from the schema (identical for production)",
    "tmc/publication.py": "advisory lock key derived from the schema (identical for production)",
    "tests/test_reader_interfaces.py": "allowlist limited to the files this folder ships",
}
# live files deliberately NOT ported (offline evaluation / one-off recovery / obsolete)
NOT_PORTED_PREFIXES = ("extras/", "populations/", "validation/", "reports/", "logs/", "assets/hf_cache/", ".venv/", ".git/", "__pycache__/", ".pytest_cache/")
NOT_PORTED_FILES = {
    "scripts/build_eval_population.py", "scripts/build_gpt_batches.py", "scripts/build_gpt_rerun.py", "scripts/validate_gpt_returned.py",
    "scripts/build_window_population.py", "scripts/run_window_backfill.py", "scripts/run_backward_weeks.py", "scripts/build_a0_ground_truth.py",
    "scripts/copy_a0_ground_truth_db.py", "scripts/build_event_map.py", "scripts/encode_probe.py", "scripts/run_loop.sh", "scripts/run_pipeline_nohup.sh",
    "scripts/run_production_catchup.sh", "scripts/run_cycle_nohup.sh", "scripts/weekly_policy_evaluation.sh.bak",
    "analysis/baseline_metrics.py", "analysis/embedding_parity.py", "analysis/measure_at_scale.py", "analysis/writer_activity_sampler.py",
    "analysis/xmin_realwriter_recall.py", "scripts/map_events.py.bak",
    "tests/test_gpt_batches.py", "tests/test_gpt_returned.py", "tests/test_evalset_population.py", "tests/test_extras_provenance.py",
    "tmc/metrics/baseline.py", ".env", ".env.bak-20261029-ipchange", ".gitignore", "pyproject.toml", "README.md", "PIPELINE.md",
    "requirements-classify.txt", "requirements-pipeline.txt", ".env.example",
}
NOT_PORTED_PREFIX_DIRS = ("tmc/evalset/",)
# these names are replaced by gtm equivalents
REPLACED_BY = {"scripts/run_cycle_nohup.sh": "gtm supervisor + scripts/watchdog.sh", "scripts/monitor_pipeline.py": "same file, extended"}

ENV_INTERNAL_OK = {"HOME", "PATH", "PYTHONUNBUFFERED", "HF_HUB_OFFLINE", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "PGOPTIONS", "TMC_ALLOW_PRODUCTION_MIGRATION",
                   "TMC_ALLOW_PRODUCTION_GATE", "TMC_STAGING_TESTS", "TMC_USE_SYSTEM_HF_CACHE", "TMC_MODEL_BACKEND", "TMC_MODEL_SERVER_URL", "TMC_MODEL_SERVER_KEY", "TMC_MODEL_TIMEOUT_S", "TMC_MODEL_RETRY_WINDOW_S", "TMC_SOURCE_TABLES", "TMC_RESOLVE_DEVICE", "TMC_CYCLE_MINUTE",
                   "FUZZ_OPS", "TMC_EMBED_API_URL", "TMC_EMBED_API_MODEL", "CUDA_VISIBLE_DEVICES", "TOKENIZERS_PARALLELISM", "HF_HOME", "TRANSFORMERS_OFFLINE",
                   "TMC_CYCLE_LOCK", "GTM_STUCK_CYCLE_MIN", "GTM_KILL_STUCK_CYCLE", "GTM_ALERT_CMD", "GTM_DATA_DIR", "TMC_SCHEMA", "USER", "TMC_ASSETS_DIR"}
TABLE_RE = re.compile(r"\{(?:s|schema|stage|HYBRID_SCHEMA|self\.schema|SCHEMA)\}\.([a-z][a-z0-9_]+)\b")
RUNTIME_TABLE_OK = ("__build", "stg_", "tmp_", "test", "src_", "_tmp", "forbid_")        # runtime tables and trigger functions
NOT_TABLES = {"json", "lock", "md", "csv"}                                                       # file names built from f"{schema}.json"


def py_files(include_tests=False):
    for d in CODE_DIRS + (("tests",) if include_tests else ()):
        for p in sorted((ROOT / d).rglob("*.py")):
            if "__pycache__" not in p.parts:
                yield p


def check_compile():
    bad = []
    for p in py_files(include_tests=True):
        try:
            compile(p.read_text(), str(p), "exec")
        except SyntaxError as exc:
            bad.append(f"{p.relative_to(ROOT)}:{exc.lineno}: {exc.msg}")
    return bad


def check_imports():
    """every package module imports; every script loads (its main() is not run)"""
    bad = []
    for p in py_files():
        rel = p.relative_to(ROOT)
        if rel.parts[0] in ("scripts", "analysis") and rel.name != "__init__.py":
            try:
                spec = importlib.util.spec_from_file_location(f"_wiring_{rel.stem}", p)
                spec.loader.exec_module(importlib.util.module_from_spec(spec))
            except SystemExit:
                pass
            except Exception as exc:                                    # noqa: BLE001
                bad.append(f"{rel}: {type(exc).__name__}: {str(exc)[:100]}")
        elif rel.name not in ("__main__.py",):
            mod = ".".join(rel.with_suffix("").parts).replace(".__init__", "")
            try:
                importlib.import_module(mod)
            except Exception as exc:                                    # noqa: BLE001
                bad.append(f"{rel}: {type(exc).__name__}: {str(exc)[:100]}")
    return bad


def check_subprocess_targets():
    """scripts/analysis files named in run_cycle.py, the supervisor, the CLI and the watchdog exist (and shell scripts are executable)"""
    bad, seen = [], set()
    for src in ("scripts/run_cycle.py", "gtm/supervisor.py", "gtm/cli.py", "gtm/watchdog.py", "gtm/rehearsal.py", "scripts/weekly_policy_evaluation.sh", "scripts/watchdog.sh"):
        text = (ROOT / src).read_text()
        for m in re.finditer(r"""["' ]((?:scripts|analysis)/[A-Za-z0-9_]+\.(?:py|sh))""", text):
            t = m.group(1)
            seen.add(t)
            if not (ROOT / t).is_file():
                bad.append(f"{src} names {t}, which does not exist")
    for t in seen:
        if t.endswith(".sh") and (ROOT / t).is_file() and not (ROOT / t).stat().st_mode & stat.S_IXUSR:
            bad.append(f"{t} is not executable")
    return bad, sorted(seen)


def check_supervisor_jobs():
    from gtm import supervisor
    bad = []
    for name, spec in supervisor.JOBS.items():
        for tok in spec["cmd"]:
            if tok.endswith((".py", ".sh")) and "/" in tok and not tok.startswith(("/tmp", "/usr")) and not (ROOT / tok).is_file() and not Path(tok).is_file():
                bad.append(f"job {name}: {tok} not found")
    return bad


def check_env_documented():
    """every env var the code reads is in .env.example, in the settings, or in the internal list"""
    names = set()
    for p in py_files():
        t = p.read_text()
        names |= set(re.findall(r"""(?:get|get_bool|environ\.get|getenv)\(\s*["']((?:TMC|GTM|HF|OMP)_[A-Z0-9_]+)["']""", t))
        names |= set(re.findall(r"""environ\[\s*["']((?:TMC|GTM)_[A-Z0-9_]+)["']""", t))
    example = (ROOT / ".env.example").read_text() if (ROOT / ".env.example").exists() else ""
    documented = set(re.findall(r"^#?\s*((?:TMC|GTM)_[A-Z0-9_]+)\s*=", example, re.M)) | ENV_INTERNAL_OK
    return sorted(n for n in names if n not in documented)


def check_self_contained():
    """no CODE path to another project or a user's home directory. Docstrings and comments may mention where code came from; string
    constants that are not docstrings may not."""
    import ast
    pat = re.compile(r"(/home/[a-z0-9_]+/|\.\./Gdelt|\.\./TM_Data|Gdelt-Hybrid-Metrics/|Topic_mod_clasf_metics_Pipeline|TM_Data/|\bGDELT_Pipeline/)")
    bad = []
    for p in py_files():
        if p.name in ("wiring.py", "doctor.py"):                 # doctor.py names the PREVIOUS pipeline on purpose: it detects it running at cutover
            continue
        tree = ast.parse(p.read_text())
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and ast.get_docstring(node, clean=False) is not None:
                docstrings.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings and pat.search(node.value):
                bad.append(f"{p.relative_to(ROOT)}:{node.lineno}: {node.value.strip()[:100]!r}")
    return bad


def check_tables(conn_factory, schema="tmc"):
    """every {schema}.<name> the code names exists in the live schema (table or view), except runtime-created names"""
    used = {}
    for p in py_files():
        for i, line in enumerate(p.read_text().splitlines(), 1):
            for t in TABLE_RE.findall(line):
                used.setdefault(t, f"{p.relative_to(ROOT)}:{i}")
    try:
        conn = conn_factory()
    except Exception as exc:                                            # noqa: BLE001
        return None, f"database not reachable: {type(exc).__name__}"
    with conn:
        cur = conn.cursor()
        cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (schema,))
        have = {r[0] if not isinstance(r, dict) else r["table_name"] for r in cur.fetchall()}
    missing = {t: w for t, w in used.items() if t not in have and t not in NOT_TABLES and not any(x in t for x in RUNTIME_TABLE_OK) and not t.endswith("_")}
    return sorted(f"{t} (first used at {w})" for t, w in missing.items()), f"{len(used)} distinct tables named, {len(have)} exist in {schema}"


# ------------------------------------------------------------------------------------------------------------------ parity with the live pipeline
def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def parity(live=None):
    """-> dict(identical=[...], modified={rel: {added, removed, intended}}, new=[...], missing_unexplained=[...], missing_explained=[...])"""
    live = Path(live or LIVE)
    res = dict(identical=[], modified={}, new=[], missing_unexplained=[], missing_explained=[], live_present=live.is_dir())
    if not live.is_dir():
        return res
    live_files = {}
    for d in ("config", "tmc", "scripts", "analysis", "tests"):
        for p in (live / d).rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix in (".py", ".sh", ".sql"):
                live_files[p.relative_to(live).as_posix()] = p
    mine = {}
    for d in ("config", "tmc", "scripts", "analysis", "tests"):
        for p in (ROOT / d).rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix in (".py", ".sh", ".sql"):
                mine[p.relative_to(ROOT).as_posix()] = p
    for rel, lp in sorted(live_files.items()):
        mp = mine.get(rel)
        if mp is None:
            ok = rel in NOT_PORTED_FILES or rel.startswith(NOT_PORTED_PREFIX_DIRS) or rel.startswith(NOT_PORTED_PREFIXES)
            (res["missing_explained"] if ok else res["missing_unexplained"]).append(rel)
        elif _sha(lp) == _sha(mp):
            res["identical"].append(rel)
        else:
            a, b = lp.read_text().splitlines(), mp.read_text().splitlines()
            d = list(difflib.unified_diff(a, b, lineterm="", n=0))
            res["modified"][rel] = dict(added=sum(1 for x in d if x.startswith("+") and not x.startswith("+++")),
                                        removed=sum(1 for x in d if x.startswith("-") and not x.startswith("---")),
                                        intended=INTENDED_CHANGES.get(rel))
    res["new"] = sorted(r for r in mine if r not in live_files)
    return res


def parity_problems(res):
    """a modified file that is not on the intended list, or a live file missing without an explanation"""
    p = [f"unexpected change: {r} (+{m['added']} -{m['removed']})" for r, m in res["modified"].items() if not m["intended"]]
    p += [f"live file not in this folder and not explained: {r}" for r in res["missing_unexplained"]]
    return p
