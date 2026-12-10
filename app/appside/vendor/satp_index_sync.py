"""
scripts/satp_index_sync.py
===========================
Offline SATP document transformation and schema-mapping module for 'satp-v1'.

Exposes:
  - TABLES: tuple of 6 TableSpec instances, each with a distinct doc_type.
  - TableSpec: specification mapping table schema to search index document fields.
  - build_document(spec, row): converts a database row into an index document shape (doc_id, doc, text).

This module operates 100% offline (no DB connections, no network calls).
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, Optional, Tuple


@dataclass(frozen=True)
class TableSpec:
    table: str
    doc_type: str
    id_col: str
    date_col: Optional[str] = None
    title_col: Optional[str] = None
    content_col: Optional[str] = None
    url_col: Optional[str] = None


TABLES: Tuple[TableSpec, ...] = (
    TableSpec(
        table="satp_terrorism_updates",
        doc_type="terrorism_update",
        id_col="update_id",
        date_col="update_date",
        title_col="headline",
        content_col="summary",
        url_col="url",
    ),
    TableSpec(
        table="satp_incidents",
        doc_type="incident",
        id_col="incident_id",
        date_col="incident_date",
        title_col=None,
        content_col="description",
        url_col="source_url",
    ),
    TableSpec(
        table="satp_second_sight_articles",
        doc_type="second_sight",
        id_col="article_id",
        date_col="article_date",
        title_col="title",
        content_col="article",
        url_col="url",
    ),
    TableSpec(
        table="satp_assessment",
        doc_type="assessment",
        id_col="assessment_id",
        date_col=None,
        title_col=None,
        content_col="content",
        url_col="url",
    ),
    TableSpec(
        table="satp_documents",
        doc_type="document",
        id_col="document_id",
        date_col=None,
        title_col="document_title",
        content_col="text_content",
        url_col="document_url",
    ),
    TableSpec(
        table="satp_militant_groups",
        doc_type="militant_group",
        id_col="id",
        date_col=None,
        title_col="group_name",
        content_col="content",
        url_col="url",
    ),
)


def _normalize_whitespace(text: str) -> str:
    """Normalize repeated whitespace, carriage returns, and newlines into single spaces."""
    if not text:
        return ""
    return " ".join(text.split())


def _format_date(val: Any) -> Optional[str]:
    """Format date / datetime or string to YYYY-MM-DD."""
    if val is None:
        return None
    if isinstance(val, (datetime, date)):
        return val.strftime("%Y-%m-%d")
    s = str(val).strip()
    return s if s else None


def _format_datetime(val: Any) -> Optional[str]:
    """Format datetime or string to ISO-8601 string."""
    if val is None:
        return None
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    s = str(val).strip()
    return s if s else None


def _parse_int(val: Any) -> Optional[int]:
    """Parse integer value safely."""
    if val is None:
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return val


def _parse_bool(val: Any) -> bool:
    """Parse boolean value from string or bool."""
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "t", "yes")
    return bool(val)


def _parse_json(val: Any) -> Any:
    """Parse JSON string to dict/list, or return as is if already a structure."""
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            return val
    return val


def build_document(spec: TableSpec, row: Dict[str, Any]) -> Tuple[str, Dict[str, Any], str]:
    """
    Build an indexable document conforming to 'satp-v1'.

    Returns:
        (doc_id, doc, text)
        - doc_id: Unique string identifier formatted as '{doc_type}-{id}'.
        - doc: Dictionary containing all indexed metadata and structured attributes.
        - text: Normalized string combining title and content used for search and embeddings.
    """
    # 1. Source ID and Document ID
    raw_id = row.get(spec.id_col)
    source_id = _parse_int(raw_id)
    doc_id = f"{spec.doc_type}-{raw_id}"

    # 2. Title and Content extraction
    title = row.get(spec.title_col) if spec.title_col else None
    raw_content = row.get(spec.content_col) if spec.content_col else None
    content = raw_content if raw_content is not None else ""

    # 3. Build normalized text (Title-first, followed by content)
    text_parts = []
    if title:
        text_parts.append(str(title))
    if content:
        text_parts.append(str(content))

    text = _normalize_whitespace(" ".join(text_parts))

    # 4. Content Hash calculation
    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

    # 5. Event Date & Timestamp formatting
    event_date = None
    if spec.date_col and row.get(spec.date_col) is not None:
        event_date = _format_date(row[spec.date_col])

    scraped_at = _format_datetime(row.get("scraped_at"))

    # 6. Base document mapping (satp-v1 shape)
    doc: Dict[str, Any] = {
        "doc_id": doc_id,
        "doc_type": spec.doc_type,
        "source_id": source_id,
        "title": title,
        "content": content,
        "content_hash": content_hash,
        "event_date": event_date,
        "scraped_at": scraped_at,
        "country": row.get("country"),
        "url": row.get(spec.url_col) if spec.url_col else row.get("url"),
        "source_domain": "www.satp.org",
        "schema_version": "satp-v1",
    }

    # 7. Table-specific extra attributes
    if spec.table == "satp_terrorism_updates":
        pass

    elif spec.table == "satp_incidents":
        desc_hash = row.get("description_hash")
        if desc_hash is None and content:
            desc_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
        doc["description_hash"] = desc_hash
        if desc_hash:
            doc["content_hash"] = desc_hash
        if "source_url" in row:
            doc["source_url"] = row["source_url"]

    elif spec.table == "satp_assessment":
        if "year" in row:
            doc["year"] = _parse_int(row.get("year"))
        if "has_table" in row:
            doc["has_table"] = _parse_bool(row.get("has_table"))
        if "table_content" in row:
            doc["table_content"] = _parse_json(row.get("table_content"))

    elif spec.table == "satp_documents":
        if "pdf_url" in row:
            doc["pdf_url"] = row.get("pdf_url")
        if "document_title" in row:
            doc["document_title"] = row.get("document_title")
        if "document_url" in row:
            doc["document_url"] = row.get("document_url")
            

    elif spec.table == "satp_second_sight_articles":
        if "volume" in row:
            doc["volume"] = row.get("volume")

    elif spec.table == "satp_militant_groups":
        if "status" in row:
            doc["status"] = row.get("status")
        if "group_name" in row:
            doc["group_name"] = row.get("group_name")

    return doc_id, doc, text

