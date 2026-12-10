"""The code must not read the `gdelt` schemas that are retired: the 16 redundant experiment schemas, ``filtered``,
``mention_cache`` and the old raw feed (``raw.events`` / ``raw.mentions`` / ``raw.gkg`` / ``raw.ingest_log``).

Static (no database): the SQL string constants of every backend module are scanned, and the call graph is walked from
every route the app serves, plus the startup and background-thread entry points, to prove that none of them can reach
the code of the retired S2 "thematic" source (``service.py`` still holds that code; it is unreachable).
"""

import ast
import os
import re
import sys

import pytest

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BACKEND)

from s2grid_backend import config, main, service, service_v41  # noqa: E402

RETIRED_SCHEMAS = (
    "metrics qa fm_test filtered_metrics ec_resume_test filtered_ec filtered_ec_v2 filtered_ec_v2_ab_c filtered_ec_v2_ab_d "
    "filtered_ec_v2_ab_nolegacy filtered_ecv2_prod_metrics_test_old filtered_metrics_v2 hybrid_alerts hybrid_casualty "
    "alerts_v41_loopback hybrid_metrics filtered mention_cache"
).split()
SCHEMA_REF = re.compile(r"(?<![\w.])(" + "|".join(sorted(RETIRED_SCHEMAS, key=len, reverse=True)) + r")\.[a-z_]+\b", re.I)
OLD_RAW = re.compile(r"\braw\.(events|mentions|gkg|ingest_log)\b")
SKIP_DIRS = {"tests", "sources", "__pycache__", "node_modules"}

# The thematic source's functions in service.py. They are the ONLY functions allowed to name a retired schema, and none
# of them may be reachable from what the app serves (second test below).
RETIRED_THEMATIC_FUNCTIONS = {
    "_attach_distinct_url_counts", "_cache_upsert_mentions", "_event_url", "_resolve_mention_urls",
    "_resolve_mention_urls_live", "_resolve_news", "api_event", "api_events", "match_events", "warm_mention_cache_loop",
    "ensure_mention_cache_schema",
}


def _py_files():
    for root, dirs, files in os.walk(BACKEND):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(".py"):
                yield os.path.join(root, name)


def _docstring_ids(tree):
    ids = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.body:
            first = n.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                ids.add(id(first.value))
    return ids


def _top_level_functions(tree):
    return {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def _touches_retired(fn):
    """True when the function body (docstring excluded) names a retired schema or uses the FILTERED table constant."""
    doc = _docstring_ids(fn)
    for n in ast.walk(fn):
        if isinstance(n, ast.Name) and n.id == "FILTERED":
            return True
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc:
            if SCHEMA_REF.search(n.value) or OLD_RAW.search(n.value):
                return True
    return False


def _parse(path):
    with open(path, encoding="utf-8") as fh:
        return ast.parse(fh.read(), filename=path)


def test_only_the_retired_thematic_functions_name_a_retired_schema():
    offenders = []
    for path in _py_files():
        tree = _parse(path)
        doc = _docstring_ids(tree)
        rel = os.path.relpath(path, BACKEND)
        funcs = [(n.lineno, n.end_lineno, n.name) for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for n in ast.walk(tree):
            hit = None
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc:
                m = SCHEMA_REF.search(n.value) or OLD_RAW.search(n.value)
                hit = m.group(0) if m else None
            if not hit:
                continue
            inside = [f for f in funcs if f[0] <= n.lineno <= f[1]]
            fn = min(inside, key=lambda f: f[1] - f[0])[2] if inside else "<module>"
            if rel == os.path.join("s2grid_backend", "service.py") and (fn in RETIRED_THEMATIC_FUNCTIONS or fn == "<module>"):
                continue            # the retired thematic code and its DDL string constants
            offenders.append(f"{rel}:{n.lineno} {fn}: {hit}")
    assert not offenders, "retired schema referenced outside the retired thematic functions:\n" + "\n".join(offenders)


def test_every_function_touching_a_retired_schema_in_service_is_listed_as_retired():
    funcs = _top_level_functions(_parse(os.path.join(BACKEND, "s2grid_backend", "service.py")))
    touching = {name for name, fn in funcs.items() if _touches_retired(fn)}
    assert touching <= RETIRED_THEMATIC_FUNCTIONS, f"new reader of a retired schema: {sorted(touching - RETIRED_THEMATIC_FUNCTIONS)}"


def _call_graph():
    """{(module, function): {(module, function), ...}} for service.py and service_v41.py, following plain calls
    ``f(...)`` inside a module and ``service.f(...)`` from service_v41 into service."""
    graph, names = {}, {}
    for mod, fname in (("service", "service.py"), ("service_v41", "service_v41.py")):
        tree = _parse(os.path.join(BACKEND, "s2grid_backend", fname))
        names[mod] = _top_level_functions(tree)
    for mod, funcs in names.items():
        for name, fn in funcs.items():
            out = set()
            for n in ast.walk(fn):
                if not isinstance(n, ast.Call):
                    continue
                f = n.func
                if isinstance(f, ast.Name) and f.id in funcs:
                    out.add((mod, f.id))
                elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "service" \
                        and mod == "service_v41" and f.attr in names["service"]:
                    out.add(("service", f.attr))
            graph[(mod, name)] = out
    return graph


def _reachable(graph, starts):
    seen, stack = set(), list(starts)
    while stack:
        node = stack.pop()
        if node in seen or node not in graph:
            continue
        seen.add(node)
        stack.extend(graph[node])
    return seen


def _owner(handler):
    module = getattr(handler, "__module__", "")
    key = "service_v41" if module.endswith("service_v41") else "service" if module.endswith("service") else None
    return (key, handler.__name__) if key else None


@pytest.mark.parametrize("alerts_v41", [False, True])
def test_no_served_route_or_startup_task_can_reach_the_retired_thematic_code(monkeypatch, alerts_v41):
    monkeypatch.setenv("S2_ALERTS_V41", "true" if alerts_v41 else "false")
    monkeypatch.setenv("S2_PG_DSN", "host=h dbname=gdelt user=u password=p")
    get_routes, post_routes = main._select_routes(config.s2_source())
    starts = [o for o in (_owner(h) for h in list(get_routes.values()) + list(post_routes.values())) if o]
    # startup / background entry points that main.lifespan can start in the v4.1 setup
    starts += [("service", "load_taxonomy"), ("service", "ensure_alerts_schema"),
               ("service", "api_alert_unread_count"), ("service_v41", "ensure_prefs_schema"),
               ("service_v41", "ensure_alerts_v41_schema"), ("service_v41", "poller_v41_loop")]
    assert starts, "no handlers found"
    graph = _call_graph()
    # Calls behind config.legacy_alerts_enabled(), which is hard-False (checked by the next test), are not followed:
    # a static call graph cannot see the early return.
    for gated in GATED_BY_LEGACY_ALERTS_OFF:
        graph[gated] = set()
    reached = _reachable(graph, starts)
    bad = sorted(name for mod, name in reached if mod == "service" and name in RETIRED_THEMATIC_FUNCTIONS)
    assert not bad, f"retired thematic code is reachable: {bad}"


GATED_BY_LEGACY_ALERTS_OFF = {("service", "api_alert_test")}


def test_the_legacy_alert_test_route_is_gated_off_and_touches_no_database(monkeypatch):
    """api_alert_test is the one served route that can call the retired match_events; it must answer with an error
    before running any SQL while the legacy alerts are hard-off."""
    assert config.legacy_alerts_enabled() is False

    def boom(*a, **k):
        raise AssertionError("the legacy alert test route ran SQL")

    monkeypatch.setattr(service, "q", boom)
    monkeypatch.setattr(service, "q_news", boom)
    monkeypatch.setattr(service, "write_q", boom)
    out = service.api_alert_test({"id": 1})
    assert "error" in out


def test_the_source_is_always_v41_and_a_stale_thematic_setting_only_warns(monkeypatch, caplog):
    import logging
    monkeypatch.delenv("S2_SOURCE", raising=False)
    assert config.s2_source() == "v41"
    monkeypatch.setattr(config, "_retired_source_logged", False)
    monkeypatch.setenv("S2_SOURCE", "thematic")
    with caplog.at_level(logging.WARNING, logger="backend.s2grid.config"):
        assert config.s2_source() == "v41"
        assert config.s2_source() == "v41"
    warns = [r for r in caplog.records if "retired" in r.getMessage()]
    assert len(warns) == 1                      # once, not on every request
    assert config.s2_source() == "v41"


# --- the frozen gdelt metrics schemas (filtered_ecv2_prod, filtered_ecv2_prod_metrics) are not read by served code ----
FROZEN = re.compile(r"(?<![\w.])filtered_ecv2_prod(_metrics)?\.[a-z_]+\b", re.I)
# Only the manual gazetteer loader (a script nobody serves) may name them outside service.py's legacy thematic code.
FROZEN_ALLOWED_FILES = {os.path.join("validation_backend", "gazetteer_load.py")}


def test_no_module_but_the_gazetteer_loader_reads_the_frozen_metrics_schemas():
    offenders = []
    for path in _py_files():
        rel = os.path.relpath(path, BACKEND)
        if rel in FROZEN_ALLOWED_FILES or rel == os.path.join("s2grid_backend", "service.py"):
            continue
        tree = _parse(path)
        doc = _docstring_ids(tree)
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc and FROZEN.search(n.value):
                offenders.append(f"{rel}:{n.lineno}")
    assert not offenders, "frozen metrics schema read outside service.py / gazetteer_load.py:\n" + "\n".join(offenders)


@pytest.mark.parametrize("alerts_v41", [False, True])
def test_no_served_route_or_startup_task_reads_the_frozen_metrics_schemas(monkeypatch, alerts_v41):
    """service.py still holds the old thematic series/location code over filtered_ecv2_prod_metrics; under v41 the
    routes that used it are served by service_v41, and the series warmer is no longer started."""
    monkeypatch.setenv("S2_ALERTS_V41", "true" if alerts_v41 else "false")
    monkeypatch.setenv("S2_PG_DSN", "host=h dbname=gdelt user=u password=p")
    get_routes, post_routes = main._select_routes(config.s2_source())
    starts = [o for o in (_owner(h) for h in list(get_routes.values()) + list(post_routes.values())) if o]
    starts += [("service", "load_taxonomy"), ("service", "ensure_alerts_schema"), ("service", "api_alert_unread_count"),
               ("service_v41", "ensure_prefs_schema"), ("service_v41", "ensure_alerts_v41_schema"),
               ("service_v41", "poller_v41_loop")]
    funcs = _top_level_functions(_parse(os.path.join(BACKEND, "s2grid_backend", "service.py")))
    touching = set()
    for name, fn in funcs.items():
        doc = _docstring_ids(fn)
        if any(isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in doc and FROZEN.search(n.value)
               for n in ast.walk(fn)):
            touching.add(name)
    graph = _call_graph()
    for gated in GATED_BY_LEGACY_ALERTS_OFF:
        graph[gated] = set()
    reached = {name for mod, name in _reachable(graph, starts) if mod == "service"}
    assert not (reached & touching), f"served code reaches the frozen metrics schema: {sorted(reached & touching)}"
