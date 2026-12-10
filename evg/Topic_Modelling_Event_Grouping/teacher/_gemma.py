"""Isolated access to the latest news_split_pipeline modules (gemma_client, prompts, schemas, validators) without clashing with the
project's own `config` module: the pipeline's config.py is loaded under the name `config` only while those modules are imported,
and the previous `config` (if any) is restored afterwards. No pipeline file is modified."""
import importlib.util, sys, os, pathlib, asyncio, json, time, random

ROOT = pathlib.Path(__file__).resolve().parents[1]
STORE = ROOT / "store"
PIPE = pathlib.Path(os.environ["NEWS_PIPE_DIR"]) if os.environ.get("NEWS_PIPE_DIR") else pathlib.Path("/home/sherya/anjali/news_media/news_split_pipeline")   # hosted package: NEWS_PIPE_DIR
TAXONOMY = pathlib.Path(os.environ["TAXONOMY_JSON"]) if os.environ.get("TAXONOMY_JSON") else pathlib.Path("/home/sherya/anjali/news_media/LAYA_pack_full/TM_BASE/TM_Data/imbalance/laya/data/taxonomy_v41.json")


def _load():
    prev = sys.modules.get("config")
    spec = importlib.util.spec_from_file_location("config", PIPE / "config.py")
    cfg = importlib.util.module_from_spec(spec); sys.modules["config"] = cfg; spec.loader.exec_module(cfg)
    sys.path.insert(0, str(PIPE))
    try:
        import gemma_client, prompts, schemas, validators, preprocess  # noqa: F401
    finally:
        sys.path.remove(str(PIPE))
        if prev is not None:
            sys.modules["config"] = prev
        else:
            sys.modules.pop("config", None)
    return cfg, gemma_client, prompts, schemas, validators


cfg, gemma_client, prompts, schemas, validators = _load()
GemmaPool, parse_json = gemma_client.GemmaPool, gemma_client.parse_json


async def make_pool(cache_name, concurrency=8):
    pool = GemmaPool(STORE / f"teacher_cache_{cache_name}.jsonl")
    for ep in pool.eps:
        ep.sem = asyncio.Semaphore(concurrency)
    h = await pool.health()
    live = [x for x in h if x[1]]
    if not live:
        raise RuntimeError(f"no live Gemma endpoint: {h}")
    return pool


_ST = [0.0, {}]


def status():
    """store/resmon_status.json (written every 15 s by the coordinator), re-read at most every 5 s"""
    if time.time() - _ST[0] > 5:
        try:
            _ST[1] = json.loads((STORE / "resmon_status.json").read_text())
        except Exception:  # noqa: BLE001
            pass
        _ST[0] = time.time()
    return _ST[1]


async def wait_clear(max_wait=900):
    """pause new requests while the shared Gemma server is under pressure or down (coordinator budget); never raises"""
    waited = 0
    while waited < max_wait:
        st = status()
        if not (st.get("flags", {}).get("gemma_pressure") or st.get("gemma_up") is False):
            return
        await asyncio.sleep(5); waited += 5


async def ask(pool, system, user, model_cls, temperature=0.0, sample=0, tag="", max_tokens=1500, retries=2):
    """grammar-mode structured call -> (obj or None, error). Honours the server-pressure flag; exponential backoff + jitter on errors."""
    schema = model_cls.model_json_schema()
    err = None
    for k in range(retries):
        await wait_clear()
        if k:
            await asyncio.sleep(min(30, 2 ** k) + random.random())
        try:
            res = await pool.chat(system, user + (f"\n\nYour previous answer was invalid: {err}. Return corrected JSON only." if err else ""),
                                  schema, model_cls.__name__, temperature, mode="grammar", sample=sample, prefer=sample, tag=tag, max_tokens=max_tokens)
            return model_cls.model_validate(parse_json(res["raw"])), None
        except Exception as e:  # noqa: BLE001
            err = str(e)[:300]
    return None, err
