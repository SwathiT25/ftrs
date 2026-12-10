"""Modules the summarizer was written against, vendored rather than shared.

``backend/app/config.py``, ``backend/app/agents/llm_client.py`` and
``backend/rag_pipeline_updated/{contracts,retrieval,retrieval_clients}.py``
exist in this repository under those exact names, but they are the social/news
pipeline's own much larger versions -- diffing them against the summarizer's
copies gives thousands of differing lines. Importing the shared ones here would
either break the summarizer or force changes on the other two backends, so the
trimmed variants live in this package and nothing outside ``summarizer_backend``
imports them.
"""
