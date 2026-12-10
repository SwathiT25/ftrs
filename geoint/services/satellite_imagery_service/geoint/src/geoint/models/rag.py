"""RAG / assistant domain models."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class QueryRequest:
    query: str
    mode: str = "change_detection"


@dataclass
class RAGResponse:
    success: bool
    flow: str
    summary: str
    intent: Optional[str] = None
    rows: Optional[List[Dict[str, Any]]] = None
    sql: Optional[str] = None
    error: Optional[str] = None
