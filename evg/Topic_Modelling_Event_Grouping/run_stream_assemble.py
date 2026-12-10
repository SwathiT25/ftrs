"""Assemble store/<run>/items_enriched.parquet (see store/SCHEMA.md) from items_cls (zones after the review band), frames (T3 + norm) and entities (M2).
Usage: python run_stream_assemble.py <run_dir>   (logic lives in assemble_items.py, shared with run_daily.py)"""
import sys, pathlib
ROOT = pathlib.Path(__file__).resolve().parent; sys.path.insert(0, str(ROOT))
from assemble_items import assemble

if __name__ == "__main__":
    X = assemble(sys.argv[1])
    print(len(X), "items |", X.zone.value_counts().to_dict(), "| in-scope with is_event:", int(((X.zone == "in_scope") & X.is_event).sum()), "| published_date:", X.published_date.min(), "->", X.published_date.max())
