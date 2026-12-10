"""Explicit compatibility lists for stored-vector provenance and inference configurations (default policy: equality only).

ALLOWED_INGEST_VERSIONS: OpenSearch `ingest_version` values for which analysis/embedding_parity.py has PASSED (fallback encoder vs the
stored vectors, label agreement 1.0) measured PER VERSION. A stored vector whose version is not listed is not reused: the document
is regenerated (changed inputs) or reported as unvalidated provenance. Adding a version here is a decision backed by a parity report.
"""

# 2026-10-26 parity per version (reports/evidence/embedding_parity_ingest_*.json, 100 docs each, CPU fallback encode): 1.2.0 PASS; 1.1.0 FAIL
# (1 of 100 documents, a 19,236-token article, cosine 0.9797 < the pre-declared per-document floor 0.99). Only a version that PASSED is listed.
ALLOWED_INGEST_VERSIONS = frozenset({"1.2.0"})
ALLOWED_EMBEDDING_MODELS = frozenset({"bge-m3"})
