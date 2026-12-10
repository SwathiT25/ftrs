"""Paths and constants for Topic_Modelling_Event_Grouping (item-level news intelligence POC)."""
import os, pathlib

ROOT = pathlib.Path(__file__).resolve().parent
NM = pathlib.Path(os.environ.get("NM_DIR", "/home/sherya/anjali/news_media"))
PIPE = pathlib.Path(os.environ["NEWS_PIPE_DIR"]) if os.environ.get("NEWS_PIPE_DIR") else NM / "news_split_pipeline"   # latest distinct-news-item pipeline (read only); NEWS_PIPE_DIR overrides (client servers)
PIPE_OUT = PIPE / "outputs"
TAXONOMY = pathlib.Path(os.environ["TAXONOMY_JSON"]) if os.environ.get("TAXONOMY_JSON") else NM / "LAYA_pack_full/TM_BASE/TM_Data/imbalance/laya/data/taxonomy_v41.json"
LEGACY_NPZ = pathlib.Path(os.environ["LEGACY_NPZ"]) if os.environ.get("LEGACY_NPZ") else NM / "LAYA_pack_full/TM_BASE/TM_Data/imbalance/cache/phase_b/data.npz"   # 87,935 article-level rows (old definitions)
LEGACY_TEXTS = NM / "LAYA_pack_full/TM_BASE/TM_Data/imbalance/laya/data/texts.jsonl"
ACLED_DIR = NM / "acled_scraper/data"
MMT = pathlib.Path(os.environ.get("MMT_DIR", "/home/sherya/Sharan/Multi_model_Training"))
STORE = pathlib.Path(os.environ["STORE_DIR"]) if os.environ.get("STORE_DIR") else ROOT / "store"
EXT = pathlib.Path(os.environ["EXT_DIR"]) if os.environ.get("EXT_DIR") else ROOT / "external"   # EXT_DIR: geonames etc. (repo copy: processing/evg/fetch_data.sh)
LOGS = ROOT / "logs"
HF_HOME = pathlib.Path.home() / ".cache/huggingface"

# result sets of the latest pipeline: name -> (all_results.json, role)
SETS = {
    "bulk": (PIPE_OUT / "bulk/run_bulk/all_results.json", "train"),
    "sources100": (PIPE_OUT / "sources100/run_sources100/all_results.json", "train"),
    "trusted50": (PIPE_OUT / "trusted50/run_trusted50/all_results.json", "train"),
    "dev": (PIPE_OUT / "run_v6/all_results.json", "dev"),            # tuning
    "heldout": (PIPE_OUT / "heldout/run_final/all_results.json", "heldout"),   # final test only
}
DOMAINS = [f"D0{i}" for i in range(0, 10)]
GEMMA_ENV = PIPE / ".env"


def load_env(path=None):
    """Load KEY=VALUE lines (Gemma endpoint config from the pipeline .env, DB credentials from ./.env) into os.environ."""
    for p in ([pathlib.Path(path)] if path else [GEMMA_ENV, ROOT / ".env"]):
        if p.exists():
            for line in p.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"'))
