"""Report Generator + Daily Digest backend (was Summarizer-Dashboard-main).

Owns every path under ``/api/summarizer``. Self-contained: its trimmed copies of
the LLM client and retrieval modules live in ``_vendor/`` rather than importing
the larger diverged versions under ``backend/app/`` and
``backend/rag_pipeline_updated/``.
"""
