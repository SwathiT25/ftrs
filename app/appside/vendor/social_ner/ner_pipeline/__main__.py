"""
Command line:

  python -m ner_pipeline check-config                 # validate table config (no DB needed)
  python -m ner_pipeline status                       # pending rows per table (read-only)
  python -m ner_pipeline audit                        # rows that should already have entities (exit 1 if any)
  python -m ner_pipeline run --once --dry-run         # run the model on pending rows, print, write nothing
  python -m ner_pipeline run --once                   # drain what is pending, then exit (cron)
  python -m ner_pipeline run                          # long-running worker (service / container)

Forward-only safety: set NER_SINCE (ISO timestamp) so only posts created after it are processed.
Pass --all to process every pending row, including old history (use with care on big tables).
"""
import argparse
import logging
import os
import sys

from . import config as C


def main(argv=None):
    ap = argparse.ArgumentParser(prog="ner_pipeline", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-config")
    for name in ("status", "audit", "run"):
        p = sub.add_parser(name)
        p.add_argument("--tables", help="comma list; default = all enabled tables")
        p.add_argument("--all", action="store_true", help="ignore NER_SINCE (process old rows too)")
        if name == "audit":
            p.add_argument("--older-than-minutes", type=int, default=None,
                           help="default: max(120, 2 x NER_TRANSLATION_GRACE_MINUTES)")
        if name == "run":
            p.add_argument("--once", action="store_true", help="drain pending rows then exit")
            p.add_argument("--dry-run", action="store_true", help="print results, write nothing")
            p.add_argument("--limit", type=int, default=0, help="stop a table after about N rows (testing)")
    a = ap.parse_args(argv)

    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    C.validate()
    if a.cmd == "check-config":
        for t in C.TABLES:
            print(f"{'on ' if t.enabled else 'OFF'} {t.table:26} id={t.id_col:11} mode={t.write_mode:9} "
                  f"text={','.join(t.text_cols)} | translated={','.join(t.translated_cols)}"
                  + (f"   # {t.note}" if t.note else ""))
        print(f"\n{len(C.TABLES)} tables OK ({sum(t.enabled for t in C.TABLES)} enabled)")
        return 0

    s = C.Settings.from_env()
    if a.tables:
        s.tables = tuple(x.strip() for x in a.tables.split(",") if x.strip())
        unknown = [x for x in s.tables if x not in C.BY_NAME]
        if unknown:
            sys.exit(f"unknown table(s): {unknown}")
    if not a.all and s.since is None:
        sys.exit("NER_SINCE is not set. Set it to the go-live timestamp (e.g. 2026-11-20T00:00:00Z) so only "
                 "new posts are processed, or pass --all to process all pending rows.")

    from .model import NerModel
    from .worker import Worker
    w = Worker(s, NerModel(s.model_id, s.batch_size, s.max_chars, s.device), use_since=not a.all)
    if a.cmd == "status":
        for table, n in w.status().items():
            print(f"{table:26} pending={n}")
        return 0
    if a.cmd == "audit":
        older = a.older_than_minutes or max(120, 2 * s.grace_minutes)
        res = w.audit(older)
        for table, n in res.items():
            print(f"{table:26} overdue={n}{'   <-- CHECK' if n else ''}")
        bad = sum(res.values())
        print(f"\n{'OK: no overdue rows' if not bad else f'{bad} overdue rows'} (pending, with text, older than {older} min)")
        return 1 if bad else 0   # non-zero exit code -> usable as a monitoring probe
    w.install_signal_handlers()
    if a.once or a.dry_run:
        print(w.run_once(dry_run=a.dry_run, limit_rows=a.limit))
    else:
        w.run_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
