"""Command-line entry point for the live GDELT agentic RAG pipeline."""

from __future__ import annotations

import argparse
import sys

from .app_support import (
    DEFAULT_OPENSEARCH_TIMEOUT_S,
    MAX_OPENSEARCH_TIMEOUT_S,
    DEFAULT_RERANKER_TIMEOUT_S,
    AppConfig,
    build_pipeline_from_config,
)
from .index_profile import DEFAULT_INDEX_GRAIN, VALID_INDEX_GRAINS
from .retrieval import (
    DEFAULT_RERANKER_WORKERS,
    MAX_RERANKER_WORKERS,
    MIN_RERANKER_WORKERS,
)
from .planner import DEFAULT_PLANNER_MAX_TOKENS, MAX_PLANNER_MAX_TOKENS
from .reasoning import DEFAULT_REASONING_MAX_TOKENS, MAX_REASONING_MAX_TOKENS
from .specialist_reasoning import DEFAULT_SPECIALIST_MAX_TOKENS, MAX_SPECIALIST_MAX_TOKENS
from .pipeline import AgenticRAGPipeline
from .tracing import DEFAULT_ENDPOINT, enable_tracing


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run query planning, hybrid retrieval, and one final synthesis pass."
    )
    parser.add_argument("query", help="User question")
    parser.add_argument("--as-of", help="ISO date YYYY-MM-DD; defaults to today")
    parser.add_argument("--llm-endpoint", required=True, help="OpenAI-compatible LLM base URL")
    parser.add_argument("--llm-model", required=True)
    parser.add_argument("--planner-model", help="Optional planner model; defaults to --llm-model")
    parser.add_argument("--india-router-model", help="Optional India-router model; defaults to --llm-model")
    parser.add_argument(
        "--planner-max-tokens",
        type=int,
        default=DEFAULT_PLANNER_MAX_TOKENS,
        help=(
            "Closed JSON planner output cap "
            f"(1-{MAX_PLANNER_MAX_TOKENS}; default {DEFAULT_PLANNER_MAX_TOKENS})"
        ),
    )
    parser.add_argument("--embedding-endpoint", default="http://192.168.200.22:11450/v1/embeddings")
    parser.add_argument("--embedding-model", default="bge-m3")
    parser.add_argument("--opensearch-url", default="http://10.10.180.48:9200")
    parser.add_argument("--opensearch-index", default="gdelt-chunks")
    parser.add_argument("--opensearch-user")
    parser.add_argument(
        "--index-grain",
        choices=sorted(VALID_INDEX_GRAINS),
        default=DEFAULT_INDEX_GRAIN,
        help=(
            "OpenSearch index document grain: 'chunk' (gdelt-chunks, default) "
            "or 'article' (full-articles-v1)"
        ),
    )
    parser.add_argument(
        "--opensearch-timeout-s",
        type=float,
        default=DEFAULT_OPENSEARCH_TIMEOUT_S,
        help=(
            "Per-request OpenSearch timeout in seconds, including _msearch "
            f"(>0, <={MAX_OPENSEARCH_TIMEOUT_S:g}; default {DEFAULT_OPENSEARCH_TIMEOUT_S:g})"
        ),
    )
    parser.add_argument("--reranker-endpoint", help="Optional BGE reranker endpoint")
    parser.add_argument("--reranker-model", default="bge-reranker")
    parser.add_argument("--reranker-style", choices=("jina", "tei"), default="jina")
    parser.add_argument(
        "--reranker-timeout-s",
        type=float,
        default=DEFAULT_RERANKER_TIMEOUT_S,
        help="Per-request reranker timeout in seconds (>0, <=600; default 120)",
    )
    parser.add_argument(
        "--reasoning-max-tokens",
        type=int,
        default=DEFAULT_REASONING_MAX_TOKENS,
        help=(
            "Final-synthesis output cap "
            f"(1-{MAX_REASONING_MAX_TOKENS}; default {DEFAULT_REASONING_MAX_TOKENS})"
        ),
    )
    parser.add_argument(
        "--disable-specialist-reasoning",
        action="store_true",
        help="Disable bounded parallel analytical memos before synthesis",
    )
    parser.add_argument(
        "--disable-auto-clear-knn-cache",
        action="store_true",
        help="Disable temporary automatic index-scoped k-NN cache clearing before vector retrieval",
    )
    parser.add_argument(
        "--specialist-workers", type=int, choices=(1, 2, 3, 4), default=4,
        help="Concurrent specialist workers (1-4; default 4)",
    )
    parser.add_argument(
        "--specialist-max-tokens", type=int, default=DEFAULT_SPECIALIST_MAX_TOKENS,
        help=f"Per-specialist JSON output cap (1-{MAX_SPECIALIST_MAX_TOKENS}; default {DEFAULT_SPECIALIST_MAX_TOKENS})",
    )
    parser.add_argument("--bm25-k", type=int, default=30)
    parser.add_argument("--vector-k", type=int, default=30)
    parser.add_argument("--rerank-pool-k", type=int, default=20)
    parser.add_argument("--per-subquery-k", type=int, default=5)
    parser.add_argument(
        "--reranker-workers",
        type=int,
        choices=tuple(range(MIN_RERANKER_WORKERS, MAX_RERANKER_WORKERS + 1)),
        default=DEFAULT_RERANKER_WORKERS,
        help=(
            f"Concurrent per-subquery reranker calls "
            f"({MIN_RERANKER_WORKERS}-{MAX_RERANKER_WORKERS}; default {DEFAULT_RERANKER_WORKERS})"
        ),
    )
    parser.add_argument("--max-articles", type=int, default=20)
    parser.add_argument("--max-per-domain", type=int, default=3)
    parser.add_argument("--adjacent-radius", type=int, choices=(0, 1, 2), default=1)
    parser.add_argument("--max-evidence-chunks", type=int, default=60)
    parser.add_argument("--max-evidence-chars", type=int, default=120_000)
    parser.add_argument("--trace", action="store_true", help="Enable optional Phoenix tracing")
    parser.add_argument("--trace-endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument(
        "--insecure-tls",
        action="store_true",
        help="Disable TLS verification for configured HTTPS services",
    )
    return parser


def config_from_args(args: argparse.Namespace) -> AppConfig:
    """Map parsed CLI arguments to the shared immutable :class:`AppConfig`."""
    return AppConfig(
        llm_endpoint=args.llm_endpoint,
        llm_model=args.llm_model,
        planner_model=args.planner_model,
        india_router_model=args.india_router_model,
        embedding_endpoint=args.embedding_endpoint,
        embedding_model=args.embedding_model,
        opensearch_url=args.opensearch_url,
        opensearch_index=args.opensearch_index,
        opensearch_user=args.opensearch_user,
        index_grain=args.index_grain,
        opensearch_timeout_s=args.opensearch_timeout_s,
        reranker_endpoint=args.reranker_endpoint,
        reranker_model=args.reranker_model,
        reranker_style=args.reranker_style,
        reranker_timeout_s=args.reranker_timeout_s,
        planner_max_tokens=args.planner_max_tokens,
        reasoning_max_tokens=args.reasoning_max_tokens,
        specialist_reasoning=not args.disable_specialist_reasoning,
        auto_clear_knn_cache=not args.disable_auto_clear_knn_cache,
        specialist_workers=args.specialist_workers,
        specialist_max_tokens=args.specialist_max_tokens,
        bm25_k=args.bm25_k,
        vector_k=args.vector_k,
        rerank_pool_k=args.rerank_pool_k,
        per_subquery_k=args.per_subquery_k,
        reranker_workers=args.reranker_workers,
        max_articles=args.max_articles,
        max_per_domain=args.max_per_domain,
        adjacent_radius=args.adjacent_radius,
        max_evidence_chunks=args.max_evidence_chunks,
        max_evidence_chars=args.max_evidence_chars,
        trace=args.trace,
        trace_endpoint=args.trace_endpoint,
        verify_tls=not args.insecure_tls,
    )


def build_pipeline(args: argparse.Namespace) -> AgenticRAGPipeline:
    """Wire live adapters. API keys/passwords are accepted only through env vars."""
    return build_pipeline_from_config(config_from_args(args))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.trace:
        enable_tracing(endpoint=args.trace_endpoint)
    try:
        result = build_pipeline(args).run(args.query, as_of=args.as_of)
    except Exception as exc:  # noqa: BLE001 - CLI boundary; no partial answer
        print(f"RAG run failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(result.answer.text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
