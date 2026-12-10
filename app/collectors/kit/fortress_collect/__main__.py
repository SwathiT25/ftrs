"""python -m fortress_collect {validate|run|env-keys|run-once} <feeds.yaml> [feed] ; run-once takes --feeds a,b to pick jobs"""
from __future__ import annotations
import argparse, os, signal, sys
from . import config
from .api import serve
from .ledger import Ledger
from .runner import LaneRunner, child_env

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="fortress_collect")
    ap.add_argument("cmd", choices=["validate", "run", "env-keys", "run-once"])
    ap.add_argument("config"); ap.add_argument("feed", nargs="?")
    ap.add_argument("--feeds", default="", help="run-once: comma-separated job names (default: every enabled job, file order)")
    a = ap.parse_args(argv)
    lane = config.load(a.config)
    if a.cmd == "validate":
        for f in lane.feeds:
            print(f"{f.key:40} {f.kind:8} {f.klass:8} {f.egress_profile:14} "
                  f"{(f.schedule.kind if f.schedule else 'continuous'):10} secrets={f.secrets}")
        print(f"OK: lane {lane.lane}, {len(lane.feeds)} feeds, write_mode={lane.write_mode}")
        return 0
    if a.cmd == "env-keys":  # names only, never values
        f = next(x for x in lane.feeds if x.name == a.feed)
        env, _ = child_env(f, lane.write_mode)
        print("\n".join(sorted(env))); return 0
    ledger = Ledger(os.environ.get("FC_LEDGER", f"/data/ledger/{lane.lane}.sqlite"))
    runner = LaneRunner(lane, ledger)
    if a.cmd == "run-once":
        try:
            res = runner.run_once([x for x in a.feeds.split(",") if x] or None)
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr); return 2
        for name, status in res:
            print(f"{name:32} {status}")
        ok = bool(res) and all(s == "ok" for _, s in res)
        print("OK" if ok else "FAILED" if res else "nothing to run")
        return 0 if ok else 1
    serve(runner, port=int(os.environ.get("FC_PORT", "8780")))
    signal.signal(signal.SIGTERM, lambda *_: runner.stop())
    try:
        runner.run_forever()
    except KeyboardInterrupt:
        runner.stop()
    return 0

if __name__ == "__main__":
    sys.exit(main())
