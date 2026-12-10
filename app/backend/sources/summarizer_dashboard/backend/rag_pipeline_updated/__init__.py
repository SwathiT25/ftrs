"""Minimal subset of Fotress_SNSF's rag_pipeline_updated package.

Deliberately empty (unlike the source repo's __init__.py, which eagerly
imports the whole agentic pipeline -- planner, reasoning, india_router,
query_resolver, specialist_reasoning, pipeline, conversation, memory_*).
Importing any submodule of a package always runs its __init__.py first, so
keeping this file empty is what stops the summarizer feature (which only
needs contracts/retrieval/retrieval_clients) from transitively pulling in
Yukta-agent code it never calls.
"""
