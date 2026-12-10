"""Analyst validation of one EVG event (the "Validate" button in the EVG map popup).

Kept apart from ``article_validation`` (S2, one row per article and user) on purpose: an EVG event is built from several articles and carries a
1-5 severity with its factor table, none of which fits that table's key or CHECK constraints. One row per ``(event_id, user_id)``.

The row holds two things: the analyst's OPINION (is it a real event, is the place right, is the class right, what severity level they expect, any
corrected actors/casualties, notes) and a SNAPSHOT of what the method used when the review was saved (severity S and level, the factor table, the
places and how each was resolved, the lane mix, the articles behind it), so a later re-score does not hide what the analyst saw. It never changes
anything in the EVG schema.
"""

from __future__ import annotations

import threading
from typing import Any, Literal

import psycopg2.extras
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import store

DDL = """
CREATE TABLE IF NOT EXISTS evg_validation (
    id                 BIGSERIAL PRIMARY KEY,
    event_id           TEXT        NOT NULL,
    user_id            BIGINT      NOT NULL,
    username           TEXT        NOT NULL DEFAULT '',
    relevance          TEXT        NOT NULL CHECK (relevance IN ('relevant','not_relevant')),
    relevance_reason   TEXT        NOT NULL DEFAULT '',
    location_ok        BOOLEAN,
    location_corrected JSONB,
    taxonomy_is_correct BOOLEAN,
    taxonomy_suggested TEXT        NOT NULL DEFAULT '',
    expected_level     SMALLINT    CHECK (expected_level BETWEEN 1 AND 5),
    entities_original  JSONB,
    entities_edited    JSONB,
    notes              TEXT        NOT NULL DEFAULT '',
    snapshot           JSONB       NOT NULL DEFAULT '{}'::jsonb,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT evg_validation_one_per_user UNIQUE (event_id, user_id)
);
CREATE INDEX IF NOT EXISTS evg_validation_updated_idx ON evg_validation (updated_at DESC);
"""

COLUMNS = ("id, event_id, user_id, username, relevance, relevance_reason, location_ok, location_corrected, taxonomy_is_correct, taxonomy_suggested, "
           "expected_level, entities_original, entities_edited, notes, snapshot, created_at, updated_at")
MAX_SNAPSHOT_BYTES = 60_000

_lock = threading.Lock()
_ready = False


def _ensure(cur) -> None:
    global _ready
    if _ready:
        return
    with _lock:
        if not _ready:
            cur.execute(DDL)
            _ready = True


class EvgValidationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=1, max_length=200)
    relevance: Literal["relevant", "not_relevant"]
    relevance_reason: str = Field("", max_length=200)
    location_ok: bool | None = None
    location_corrected: dict[str, Any] | None = None
    taxonomy_is_correct: bool | None = None
    taxonomy_suggested: str = Field("", max_length=200)
    expected_level: int | None = Field(None, ge=1, le=5)
    entities_original: dict[str, Any] | None = None
    entities_edited: dict[str, Any] | None = None
    notes: str = Field("", max_length=2000)
    snapshot: dict[str, Any] = Field(default_factory=dict)

    @field_validator("event_id", "relevance_reason", "taxonomy_suggested", "notes")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @field_validator("snapshot")
    @classmethod
    def _size(cls, v: dict[str, Any]) -> dict[str, Any]:
        import json
        if len(json.dumps(v, default=str)) > MAX_SNAPSHOT_BYTES:
            raise ValueError("snapshot is too large")
        return v


class EvgMineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_ids: list[str] = Field(max_length=500)


def _json(v):
    return None if v is None else psycopg2.extras.Json(v, dumps=lambda o: __import__("json").dumps(o, default=str))


def submit(payload: EvgValidationIn, user_id: int, username: str) -> dict[str, Any]:
    d = payload.model_dump()
    rel = d["relevance"] == "relevant"
    # a not-relevant answer clears everything after it, the same rule the S2 drawer applies
    vals = (
        d["event_id"], user_id, username, d["relevance"], d["relevance_reason"] if not rel else "",
        d["location_ok"] if rel else None, _json(d["location_corrected"] if rel and d["location_ok"] is False else None),
        d["taxonomy_is_correct"] if rel else None, d["taxonomy_suggested"] if rel and d["taxonomy_is_correct"] is False else "",
        d["expected_level"] if rel else None, _json(d["entities_original"]), _json(d["entities_edited"] if rel else None),
        d["notes"], _json(d["snapshot"]),
    )
    with store.connection() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        _ensure(cur)
        cur.execute(
            "INSERT INTO evg_validation (event_id, user_id, username, relevance, relevance_reason, location_ok, location_corrected, taxonomy_is_correct, "
            "taxonomy_suggested, expected_level, entities_original, entities_edited, notes, snapshot) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT ON CONSTRAINT evg_validation_one_per_user DO UPDATE SET username=EXCLUDED.username, relevance=EXCLUDED.relevance, "
            "relevance_reason=EXCLUDED.relevance_reason, location_ok=EXCLUDED.location_ok, location_corrected=EXCLUDED.location_corrected, "
            "taxonomy_is_correct=EXCLUDED.taxonomy_is_correct, taxonomy_suggested=EXCLUDED.taxonomy_suggested, expected_level=EXCLUDED.expected_level, "
            "entities_original=EXCLUDED.entities_original, entities_edited=EXCLUDED.entities_edited, notes=EXCLUDED.notes, snapshot=EXCLUDED.snapshot, "
            f"updated_at=now() RETURNING {COLUMNS}", vals)
        return dict(cur.fetchone())


def get_mine(event_id: str, user_id: int) -> dict[str, Any] | None:
    with store.connection() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        _ensure(cur)
        cur.execute(f"SELECT {COLUMNS} FROM evg_validation WHERE event_id=%s AND user_id=%s", (event_id, user_id))
        r = cur.fetchone()
        return dict(r) if r else None


def mine_summary(event_ids: list[str], user_id: int) -> dict[str, Any]:
    ids = [e for e in dict.fromkeys(x.strip() for x in event_ids) if e]
    if not ids:
        return {}
    with store.connection() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        _ensure(cur)
        cur.execute("SELECT event_id, relevance, expected_level FROM evg_validation WHERE user_id=%s AND event_id = ANY(%s)", (user_id, ids))
        return {r["event_id"]: {"relevance": r["relevance"], "expected_level": r["expected_level"]} for r in cur.fetchall()}


def list_all(limit: int, offset: int, event_id: str | None) -> list[dict[str, Any]]:
    with store.connection() as conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        _ensure(cur)
        if event_id:
            cur.execute(f"SELECT {COLUMNS} FROM evg_validation WHERE event_id=%s ORDER BY updated_at DESC LIMIT %s OFFSET %s", (event_id, limit, offset))
        else:
            cur.execute(f"SELECT {COLUMNS} FROM evg_validation ORDER BY updated_at DESC LIMIT %s OFFSET %s", (limit, offset))
        return [dict(r) for r in cur.fetchall()]
