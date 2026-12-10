"""
backend/services/validation_service.py

Manages persistence, querying, and summary metrics for URL and Keyword
validation executions in the Trusted Sources Scraper.
"""
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

from backend.database import SessionLocal
from backend.models import ValidationExecution

logger = logging.getLogger("keywordscout.validation_service")


def record_validation(
    validation_type: str,
    target_identifier: str,
    status: str,
    target_name: Optional[str] = None,
    failure_reason: Optional[str] = None,
    diagnostic_code: Optional[str] = None,
    urls_discovered: int = 0,
    articles_extracted: int = 0,
    articles_persisted: int = 0,
    duration_seconds: float = 0.0,
    adapter_detected: Optional[str] = None,
    adapter_class: Optional[str] = None,
    adapter_config_file: Optional[str] = None,
    adapter_valid: bool = False,
    discovery_method: Optional[str] = None,
    sample_article: Optional[Dict[str, Any]] = None,
    payload: Optional[Dict[str, Any]] = None,
    db: Optional[Session] = None,
) -> int:
    """
    Persists a URL or Keyword validation execution into validation_executions table.
    Returns the created record ID.
    """
    owns_session = False
    if db is None:
        db = SessionLocal()
        owns_session = True

    try:
        sample_json_str = json.dumps(sample_article, default=str) if sample_article else None
        payload_json_str = json.dumps(payload, default=str) if payload else None

        record = ValidationExecution(
            validation_type=validation_type.upper(),
            target_identifier=target_identifier,
            target_name=target_name,
            status=status.upper(),
            failure_reason=failure_reason,
            diagnostic_code=diagnostic_code,
            urls_discovered=urls_discovered,
            articles_extracted=articles_extracted,
            articles_persisted=articles_persisted,
            duration_seconds=round(duration_seconds, 3),
            adapter_detected=adapter_detected,
            adapter_class=adapter_class,
            adapter_config_file=adapter_config_file,
            adapter_valid=adapter_valid,
            discovery_method=discovery_method,
            sample_article_json=sample_json_str,
            payload_json=payload_json_str,
            created_at=datetime.now(timezone.utc),
        )
        db.add(record)
        db.commit()
        db.refresh(record)
        return record.id
    except Exception as exc:
        if owns_session:
            db.rollback()
        logger.error("[ValidationService] Failed to record validation execution: %s", exc)
        return -1
    finally:
        if owns_session:
            db.close()


def get_validation_summary(db: Session) -> Dict[str, Any]:
    """
    Aggregates validation statistics for dashboard KPI cards.
    """
    total = db.query(func.count(ValidationExecution.id)).scalar() or 0

    # URL stats
    url_rows = (
        db.query(ValidationExecution.status, func.count(ValidationExecution.id))
        .filter(ValidationExecution.validation_type == "URL")
        .group_by(ValidationExecution.status)
        .all()
    )
    url_stats = {r[0]: r[1] for r in url_rows}
    url_total = sum(url_stats.values())

    # Keyword stats
    kw_rows = (
        db.query(ValidationExecution.status, func.count(ValidationExecution.id))
        .filter(ValidationExecution.validation_type == "KEYWORD")
        .group_by(ValidationExecution.status)
        .all()
    )
    kw_stats = {r[0]: r[1] for r in kw_rows}
    kw_total = sum(kw_stats.values())

    latest = db.query(ValidationExecution.created_at).order_by(desc(ValidationExecution.id)).first()
    latest_ts = latest[0].isoformat() if latest and latest[0] else None

    return {
        "total_validations": total,
        "url_validations": {
            "total": url_total,
            "pass": url_stats.get("PASS", 0) + url_stats.get("SUPPORTED", 0),
            "blocked": url_stats.get("BLOCKED", 0) + url_stats.get("UNSUPPORTED", 0),
            "failed": url_stats.get("FAILED", 0) + url_stats.get("TEMPORARY_ERROR", 0),
            "needs_review": url_stats.get("NEEDS_REVIEW", 0) + url_stats.get("ADDITIONAL_CONFIGURATION_REQUIRED", 0),
        },
        "keyword_validations": {
            "total": kw_total,
            "pass": kw_stats.get("PASS", 0),
            "duplicate": kw_stats.get("DUPLICATE", 0),
            "failed": kw_stats.get("FAILED", 0) + kw_stats.get("INVALID", 0),
            "needs_review": kw_stats.get("NEEDS_REVIEW", 0),
        },
        "latest_validation_at": latest_ts,
    }


def list_validations(
    db: Session,
    validation_type: Optional[str] = None,
    status: Optional[str] = None,
    search: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Dict[str, Any]:
    """
    Lists validation executions with filtering and pagination.
    """
    q = db.query(ValidationExecution)
    if validation_type and validation_type.upper() != "ALL":
        q = q.filter(ValidationExecution.validation_type == validation_type.upper())
    if status and status.upper() != "ALL":
        target_status = status.upper()
        if target_status == "PASS":
            q = q.filter(ValidationExecution.status.in_(["PASS", "SUPPORTED"]))
        elif target_status == "BLOCKED":
            q = q.filter(ValidationExecution.status.in_(["BLOCKED", "UNSUPPORTED"]))
        elif target_status == "FAILED":
            q = q.filter(ValidationExecution.status.in_(["FAILED", "TEMPORARY_ERROR"]))
        elif target_status == "NEEDS_REVIEW":
            q = q.filter(ValidationExecution.status.in_(["NEEDS_REVIEW", "ADDITIONAL_CONFIGURATION_REQUIRED"]))
        else:
            q = q.filter(ValidationExecution.status == target_status)

    if search and search.strip():
        term = f"%{search.strip()}%"
        q = q.filter(
            (ValidationExecution.target_identifier.ilike(term)) |
            (ValidationExecution.target_name.ilike(term)) |
            (ValidationExecution.diagnostic_code.ilike(term))
        )

    total_count = q.count()
    records = q.order_by(desc(ValidationExecution.id)).offset(offset).limit(limit).all()

    items = []
    for r in records:
        sample_art = None
        if r.sample_article_json:
            try:
                sample_art = json.loads(r.sample_article_json)
            except Exception:
                sample_art = None

        items.append({
            "id": r.id,
            "validation_type": r.validation_type,
            "target_identifier": r.target_identifier,
            "target_name": r.target_name,
            "status": r.status,
            "failure_reason": r.failure_reason,
            "diagnostic_code": r.diagnostic_code,
            "urls_discovered": r.urls_discovered,
            "articles_extracted": r.articles_extracted,
            "articles_persisted": r.articles_persisted,
            "duration_seconds": r.duration_seconds,
            "adapter_detected": r.adapter_detected,
            "adapter_class": r.adapter_class,
            "adapter_config_file": r.adapter_config_file,
            "adapter_valid": r.adapter_valid,
            "discovery_method": r.discovery_method,
            "sample_article": sample_art,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        })

    return {
        "total": total_count,
        "items": items,
        "limit": limit,
        "offset": offset,
    }


def get_validation_by_id(db: Session, validation_id: int) -> Optional[Dict[str, Any]]:
    """
    Returns single validation execution with full parsed payload and diagnostic data.
    """
    r = db.query(ValidationExecution).filter(ValidationExecution.id == validation_id).first()
    if not r:
        return None

    sample_art = None
    if r.sample_article_json:
        try:
            sample_art = json.loads(r.sample_article_json)
        except Exception:
            sample_art = None

    payload_data = None
    if r.payload_json:
        try:
            payload_data = json.loads(r.payload_json)
        except Exception:
            payload_data = None

    return {
        "id": r.id,
        "validation_type": r.validation_type,
        "target_identifier": r.target_identifier,
        "target_name": r.target_name,
        "status": r.status,
        "failure_reason": r.failure_reason,
        "diagnostic_code": r.diagnostic_code,
        "urls_discovered": r.urls_discovered,
        "articles_extracted": r.articles_extracted,
        "articles_persisted": r.articles_persisted,
        "duration_seconds": r.duration_seconds,
        "adapter_detected": r.adapter_detected,
        "adapter_class": r.adapter_class,
        "adapter_config_file": r.adapter_config_file,
        "adapter_valid": r.adapter_valid,
        "discovery_method": r.discovery_method,
        "sample_article": sample_art,
        "payload": payload_data,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }

