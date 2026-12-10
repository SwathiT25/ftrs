"""Command-line entrypoint for the UNIFIED pipeline (routes to Flow 1 or Flow 2).

Usage:
    python -m geoint.modules.assistant.application.cli "recent change in Khurnak 1"          # -> live
    python -m geoint.modules.assistant.application.cli "top 5 regions with the most change"  # -> analytics
    python -m geoint.modules.assistant.application.cli "compare change between 2021 and 2025" --json
    python -m geoint.modules.assistant.application.cli "which region has more cloud coverage" --verbose

To skip the dispatcher and force one flow, use --analytics-only or --live-only.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys


def main() -> None:
    parser = argparse.ArgumentParser(description="Satellite unified NL query pipeline")
    parser.add_argument("query", help="Natural language question (either flow)")
    parser.add_argument("--json", action="store_true", help="Print full structured result")
    parser.add_argument("--verbose", action="store_true", help="Debug logging")
    parser.add_argument("--analytics-only", action="store_true",
                        help="Force the analytics (Flow 2) pipeline, skip the dispatcher")
    parser.add_argument("--live-only", action="store_true",
                        help="Force the live change-detection (Flow 1) pipeline, skip the dispatcher")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)
    # Also write a full trace to one file (path via ANALYTICS_LOG_FILE).
    from geoint.modules.assistant.infrastructure.tracing import setup_tracing
    log_path = setup_tracing()
    print(f"[trace log: {log_path}]", file=sys.stderr)

    if args.analytics_only:
        from geoint.modules.assistant.application.pipeline import PipelineError, run_pipeline
        try:
            result = run_pipeline(args.query)
        except PipelineError as exc:
            print(f"Error: {exc}", file=sys.stderr); sys.exit(1)
    elif args.live_only:
        from geoint.modules.assistant.application.live_pipeline import PipelineError, run_pipeline
        try:
            result = run_pipeline(args.query)
        except PipelineError as exc:
            print(f"Error: {exc}", file=sys.stderr); sys.exit(1)
    else:
        from geoint.modules.assistant.application.dispatcher import DispatcherError, run_unified
        try:
            result = run_unified(args.query)
        except DispatcherError as exc:
            print(f"Error: {exc}", file=sys.stderr); sys.exit(1)

    if args.json:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(result["answer"])


if __name__ == "__main__":
    main()
