"""Config from news_split_pipeline/.env (or the real environment). No secrets live in code."""
import os, pathlib

ROOT = pathlib.Path(__file__).resolve().parent
TAXONOMY = pathlib.Path(os.environ["TAXONOMY_JSON"]) if os.environ.get("TAXONOMY_JSON") else ROOT.parent / "LAYA_pack_full/TM_BASE/TM_Data/imbalance/laya/data/taxonomy_v41.json"   # hosted package: TAXONOMY_JSON
SAMPLES_XLSX = ROOT.parent / "D01_D09_samples/D01_D09_20_articles_each.xlsx"
TEXTS_JSONL = ROOT.parent / "LAYA_pack_full/TM_BASE/TM_Data/imbalance/laya/data/texts.jsonl"
ROOT_OUT = ROOT / "outputs"
NEWS_SET = os.environ.get("NEWS_SET", "")          # "" = dev set (outputs/), "heldout" = outputs/heldout/
OUT = ROOT_OUT / NEWS_SET if NEWS_SET else ROOT_OUT


def _load_env():
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


_load_env()
ENDPOINTS = [e.strip() for e in os.environ.get("GEMMA_ENDPOINTS", "").split(",") if e.strip()]
KEYS = [k.strip() for k in os.environ.get("GEMMA_API_KEYS", "").split(",")]
KEYS += ["none"] * (len(ENDPOINTS) - len(KEYS))
MODEL = os.environ.get("GEMMA_MODEL", "gemma-4-26b-a4b-it")
TIMEOUT_S = float(os.environ.get("GEMMA_TIMEOUT_S", "120"))
PER_ENDPOINT_CONCURRENCY = int(os.environ.get("GEMMA_PER_ENDPOINT_CONCURRENCY", "8"))
PLACEHOLDER_KEYS = {"", "PUT_KEY_HERE", "<copy from TM_Data/.env>"}
