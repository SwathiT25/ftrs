"""Tamper-evident audit log: a hash chain written in the same transaction as the change it records.

``row_hash = SHA-256(prev_hash | canonical_json(row))``. ``audit_head`` holds the chain tip and serialises
writers (``BEGIN IMMEDIATE`` on SQLite, ``SELECT ... FOR UPDATE`` on PostgreSQL). Daily *anchors* (sequence +
hash) are stored in the database **and** appended to a plain file in the Customer Data Home so a rewrite of the
whole table is detectable against material that can be shipped elsewhere (SIEM/e-mail/offline copy).
"""
from __future__ import annotations

import contextlib
import logging
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional

from .db import Conn, Store
from .util import canonical_json, new_id, now_iso

GENESIS = "0" * 64
_SENSITIVE_EXACT = {"password", "passwd", "new_password", "current_password", "old_password", "secret", "token",
                    "authorization", "cookie", "totp", "code", "recovery_code", "recovery_codes", "pepper",
                    "api_key", "csrf", "mfa_code", "challenge"}
_SENSITIVE_SUFFIX = ("_password", "_secret", "_token", "_pepper")


def sanitize(value: Any) -> Any:
    """Recursively redact anything credential-like before it can reach the log."""
    if isinstance(value, Mapping):
        out = {}
        for k, v in value.items():
            lk = str(k).lower()
            out[k] = "[redacted]" if lk in _SENSITIVE_EXACT or lk.endswith(_SENSITIVE_SUFFIX) else sanitize(v)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize(v) for v in value]
    return value


def _row_hash(prev_hash: str, row: Mapping[str, Any]) -> str:
    payload = canonical_json({k: row[k] for k in ("seq", "event_id", "user_id", "actor", "action", "resource_type",
                                                  "resource_id", "outcome", "details_json", "ip", "created_at")})
    return hashlib.sha256(f"{prev_hash}|{payload}".encode("utf-8")).hexdigest()


@dataclass
class VerifyResult:
    ok: bool
    checked: int = 0
    problems: list[str] = field(default_factory=list)


SECURITY_LOG = logging.getLogger("geoint.security")


def _security_log(row: Mapping[str, Any], details: Optional[Mapping[str, Any]]) -> None:
    """One compact JSON line per login/security event (the tamper-evident copy lives in the database)."""
    try:
        line = {k: row[k] for k in ("seq", "action", "outcome", "actor", "resource_type", "resource_id", "ip") if row.get(k) is not None}
        if details:
            line["details"] = sanitize(details)
        SECURITY_LOG.info(json.dumps(line, default=str, separators=(",", ":")))
    except Exception:                                    # logging must never break a sign-in
        pass


class AuditLog:
    def __init__(self, store: Store, anchors_file: Optional[Path] = None):
        self.store = store
        self.anchors_file = anchors_file

    def append(self, *, actor: str, action: str, resource_type: str, resource_id: Optional[str] = None,
               outcome: str = "success", details: Optional[Mapping[str, Any]] = None, ip: Optional[str] = None,
               user_id: Optional[str] = None, conn: Optional[Conn] = None) -> int:
        with contextlib.ExitStack() as stack:
            c = conn or stack.enter_context(self.store.tx())
            head = c.one("SELECT last_seq, last_hash FROM audit_head WHERE id = 1" + c.for_update)
            if head is None:
                c.execute("INSERT INTO audit_head (id, last_seq, last_hash) VALUES (1, 0, ?)", (GENESIS,))
                head = {"last_seq": 0, "last_hash": GENESIS}
            seq = int(head["last_seq"]) + 1
            row = {
                "seq": seq, "event_id": new_id(), "user_id": user_id, "actor": actor, "action": action,
                "resource_type": resource_type, "resource_id": resource_id, "outcome": outcome,
                "details_json": canonical_json(sanitize(details)) if details else None,
                "ip": ip, "created_at": now_iso(),
            }
            digest = _row_hash(head["last_hash"], row)
            c.execute(
                "INSERT INTO audit_log (seq, event_id, user_id, actor, action, resource_type, resource_id, outcome,"
                " details_json, ip, created_at, prev_hash, row_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (seq, row["event_id"], user_id, actor, action, resource_type, resource_id, outcome,
                 row["details_json"], ip, row["created_at"], head["last_hash"], digest),
            )
            c.execute("UPDATE audit_head SET last_seq = ?, last_hash = ? WHERE id = 1", (seq, digest))
        _security_log(row, details)
        return seq

    # ------------------------------------------------------------------------------------- verify
    def verify(self) -> VerifyResult:
        result = VerifyResult(True)
        with self.store.read() as c:
            prev = GENESIS
            expected_seq = 1
            rows = c.query("SELECT * FROM audit_log ORDER BY seq")
            by_seq = {}
            for r in rows:
                by_seq[int(r["seq"])] = r["row_hash"]
                if int(r["seq"]) != expected_seq:
                    result.problems.append(f"sequence gap before seq {r['seq']} (expected {expected_seq})")
                    expected_seq = int(r["seq"])
                if r["prev_hash"] != prev:
                    result.problems.append(f"seq {r['seq']}: prev_hash does not match the previous row")
                if _row_hash(r["prev_hash"], r) != r["row_hash"]:
                    result.problems.append(f"seq {r['seq']}: row content does not match its hash (row was altered)")
                prev = r["row_hash"]
                expected_seq += 1
                result.checked += 1
            head = c.one("SELECT last_seq, last_hash FROM audit_head WHERE id = 1")
            if rows and (head is None or int(head["last_seq"]) != int(rows[-1]["seq"]) or head["last_hash"] != rows[-1]["row_hash"]):
                result.problems.append("audit_head does not match the last audit row (rows were truncated or appended out of band)")
            for a in c.query("SELECT anchor_date, last_seq, last_hash FROM audit_anchor ORDER BY anchor_date"):
                if by_seq.get(int(a["last_seq"])) != a["last_hash"]:
                    result.problems.append(f"anchor {a['anchor_date']}: seq {a['last_seq']} no longer matches the anchored hash")
        result.ok = not result.problems
        return result

    # ------------------------------------------------------------------------------------- anchors
    def write_anchor(self) -> Optional[dict[str, Any]]:
        with self.store.tx() as c:
            head = c.one("SELECT last_seq, last_hash FROM audit_head WHERE id = 1")
            if not head or int(head["last_seq"]) == 0:
                return None
            day = now_iso()[:10]
            c.execute("DELETE FROM audit_anchor WHERE anchor_date = ?", (day,))
            c.execute("INSERT INTO audit_anchor (anchor_date, last_seq, last_hash, exported_at) VALUES (?,?,?,?)",
                      (day, head["last_seq"], head["last_hash"], now_iso()))
        anchor = {"date": day, "seq": int(head["last_seq"]), "hash": head["last_hash"]}
        if self.anchors_file is not None:
            self.anchors_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.anchors_file, "a", encoding="utf-8") as fh:
                fh.write(f"{day}\t{anchor['seq']}\t{anchor['hash']}\n")
            with contextlib.suppress(OSError):
                os.chmod(self.anchors_file, 0o600)
        return anchor

    # ------------------------------------------------------------------------------------- query
    def query(self, *, since: Optional[str] = None, until: Optional[str] = None, actor: Optional[str] = None,
              action: Optional[str] = None, outcome: Optional[str] = None, resource_type: Optional[str] = None,
              before_seq: Optional[int] = None, limit: int = 100) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 5000))
        where, params = ["1=1"], []
        if since:
            where.append("created_at >= ?"); params.append(since)
        if until:
            where.append("created_at <= ?"); params.append(until)
        if actor:
            where.append("actor = ?"); params.append(actor)
        if action:
            where.append("action = ?"); params.append(action)
        if outcome:
            where.append("outcome = ?"); params.append(outcome)
        if resource_type:
            where.append("resource_type = ?"); params.append(resource_type)
        if before_seq:
            where.append("seq < ?"); params.append(int(before_seq))
        with self.store.read() as c:
            rows = c.query(f"SELECT seq, event_id, user_id, actor, action, resource_type, resource_id, outcome, "
                           f"details_json, ip, created_at FROM audit_log WHERE {' AND '.join(where)} "
                           f"ORDER BY seq DESC LIMIT {limit}", params)
        for r in rows:
            r["details"] = json.loads(r.pop("details_json")) if r.get("details_json") else None
        return rows
