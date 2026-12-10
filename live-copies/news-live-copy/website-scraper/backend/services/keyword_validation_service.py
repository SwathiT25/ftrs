"""
backend/services/keyword_validation_service.py

Comprehensive Keyword Validation Service for Trusted Sources Scraper:
1. Validates keyword syntax, whitespace, length, and boolean logic structure.
2. Performs duplicate detection against authoritative config/keywords.json
   (exact match, case-insensitive match, and normalized alias match).
3. Verifies target sources availability against authoritative config/urls.json.
4. Persists validation outcomes to validation_executions table for audit and dashboard monitoring.
"""

import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from backend.services.trusted_sources_config import load_keywords, load_sources
from backend.services.validation_service import record_validation

logger = logging.getLogger("keywordscout.keyword_validation")


def _normalize_kw(kw: str) -> str:
    """Normalize keyword string by stripping, lowering, and collapsing whitespace."""
    if not kw:
        return ""
    return re.sub(r"\s+", " ", kw.strip().lower())


def validate_boolean_syntax(query: str) -> Tuple[bool, Optional[str]]:
    """
    Validates boolean expression syntax (parentheses balance, operator placement).
    """
    # Check balanced parentheses
    depth = 0
    for char in query:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return False, "Unmatched closing parenthesis ')' detected"
    if depth != 0:
        return False, f"Unbalanced parentheses: {depth} unclosed opening parenthesis"

    # Check for dangling operators at start/end
    tokens = query.strip().split()
    if not tokens:
        return False, "Empty boolean expression"

    first = tokens[0].upper()
    last = tokens[-1].upper()
    if first in ("AND", "OR"):
        return False, f"Boolean expression cannot start with operator '{first}'"
    if last in ("AND", "OR", "NOT"):
        return False, f"Boolean expression cannot end with operator '{last}'"

    return True, None


def validate_keyword_comprehensive(
    keyword: str,
    match_type: str = "phrase",
    group: str = "general",
    notes: Optional[str] = "",
    target_source_ids: Optional[List[int]] = None,
) -> Dict[str, Any]:
    """
    Performs comprehensive validation on a proposed keyword before addition:
    - Empty / length checks
    - Authoritative duplicate detection against config/keywords.json
    - Boolean expression syntax validation (if boolean mode)
    - Source target verification against config/urls.json
    - Logs execution to validation_executions table
    """
    t0 = time.time()
    clean_kw = (keyword or "").strip()
    match_type_clean = (match_type or "phrase").strip().lower()
    if match_type_clean not in ("phrase", "boolean", "exact"):
        match_type_clean = "phrase"

    # 1. Empty Check
    if not clean_kw:
        duration = round(time.time() - t0, 3)
        diag = {
            "code": "KEYWORD_EMPTY",
            "reason": "Keyword cannot be empty or whitespace only.",
            "details": "Submitted keyword string is empty.",
            "recommendation": "Enter a valid search term or topic.",
        }
        val_id = record_validation(
            validation_type="KEYWORD",
            target_identifier=clean_kw or "[EMPTY]",
            target_name=group,
            status="FAILED",
            failure_reason=diag["reason"],
            diagnostic_code=diag["code"],
            duration_seconds=duration,
            payload={"match_type": match_type_clean, "diagnostic": diag},
        )
        return {
            "keyword": clean_kw,
            "match_type": match_type_clean,
            "group": group,
            "status": "FAILED",
            "is_valid": False,
            "is_duplicate": False,
            "duplicate_match": None,
            "diagnostic_info": diag,
            "target_sources_count": 0,
            "validation_id": val_id,
            "validation_duration_seconds": duration,
        }

    # 2. Length Check
    if len(clean_kw) < 2:
        duration = round(time.time() - t0, 3)
        diag = {
            "code": "KEYWORD_TOO_SHORT",
            "reason": f"Keyword '{clean_kw}' is too short (minimum 2 characters).",
            "details": f"Submitted keyword length is {len(clean_kw)} characters.",
            "recommendation": "Provide a descriptive term with at least 2 characters.",
        }
        val_id = record_validation(
            validation_type="KEYWORD",
            target_identifier=clean_kw,
            target_name=group,
            status="FAILED",
            failure_reason=diag["reason"],
            diagnostic_code=diag["code"],
            duration_seconds=duration,
            payload={"match_type": match_type_clean, "diagnostic": diag},
        )
        return {
            "keyword": clean_kw,
            "match_type": match_type_clean,
            "group": group,
            "status": "FAILED",
            "is_valid": False,
            "is_duplicate": False,
            "duplicate_match": None,
            "diagnostic_info": diag,
            "target_sources_count": 0,
            "validation_id": val_id,
            "validation_duration_seconds": duration,
        }

    if len(clean_kw) > 250:
        duration = round(time.time() - t0, 3)
        diag = {
            "code": "KEYWORD_TOO_LONG",
            "reason": f"Keyword exceeds maximum allowed length of 250 characters ({len(clean_kw)} chars).",
            "details": "Keywords should be concise phrases or focused boolean queries.",
            "recommendation": "Shorten the keyword phrase.",
        }
        val_id = record_validation(
            validation_type="KEYWORD",
            target_identifier=clean_kw,
            target_name=group,
            status="FAILED",
            failure_reason=diag["reason"],
            diagnostic_code=diag["code"],
            duration_seconds=duration,
            payload={"match_type": match_type_clean, "diagnostic": diag},
        )
        return {
            "keyword": clean_kw,
            "match_type": match_type_clean,
            "group": group,
            "status": "FAILED",
            "is_valid": False,
            "is_duplicate": False,
            "duplicate_match": None,
            "diagnostic_info": diag,
            "target_sources_count": 0,
            "validation_id": val_id,
            "validation_duration_seconds": duration,
        }

    # 3. Boolean Syntax Check
    if match_type_clean == "boolean":
        bool_ok, bool_err = validate_boolean_syntax(clean_kw)
        if not bool_ok:
            duration = round(time.time() - t0, 3)
            diag = {
                "code": "BOOLEAN_SYNTAX_ERROR",
                "reason": f"Boolean expression syntax error: {bool_err}",
                "details": "Boolean expressions must have balanced parentheses and valid operator placement (AND, OR, NOT).",
                "recommendation": "Fix the boolean expression syntax, e.g. '(China OR Beijing) AND military'.",
            }
            val_id = record_validation(
                validation_type="KEYWORD",
                target_identifier=clean_kw,
                target_name=group,
                status="FAILED",
                failure_reason=diag["reason"],
                diagnostic_code=diag["code"],
                duration_seconds=duration,
                payload={"match_type": match_type_clean, "diagnostic": diag},
            )
            return {
                "keyword": clean_kw,
                "match_type": match_type_clean,
                "group": group,
                "status": "FAILED",
                "is_valid": False,
                "is_duplicate": False,
                "duplicate_match": None,
                "diagnostic_info": diag,
                "target_sources_count": 0,
                "validation_id": val_id,
                "validation_duration_seconds": duration,
            }

    # 4. Duplicate Check against authoritative config/keywords.json
    norm_input = _normalize_kw(clean_kw)
    keywords_data = load_keywords()
    existing_list = keywords_data.get("keywords", [])

    duplicate_entry = None
    for item in existing_list:
        existing_kw = item.get("keyword", "")
        if _normalize_kw(existing_kw) == norm_input:
            duplicate_entry = item
            break

    if duplicate_entry:
        duration = round(time.time() - t0, 3)
        dup_id = duplicate_entry.get("id")
        dup_group = duplicate_entry.get("group", "")
        dup_enabled = duplicate_entry.get("enabled", True)
        diag = {
            "code": "KEYWORD_DUPLICATE",
            "reason": f"Keyword '{clean_kw}' is already configured in group '{dup_group}' (ID {dup_id}).",
            "details": f"Matches existing entry #{dup_id}: '{duplicate_entry.get('keyword')}' ({'Enabled' if dup_enabled else 'Disabled'}).",
            "recommendation": "Duplicate keywords are prevented. Edit or enable the existing keyword entry.",
        }
        val_id = record_validation(
            validation_type="KEYWORD",
            target_identifier=clean_kw,
            target_name=group,
            status="DUPLICATE",
            failure_reason=diag["reason"],
            diagnostic_code=diag["code"],
            duration_seconds=duration,
            payload={"match_type": match_type_clean, "duplicate_of": duplicate_entry, "diagnostic": diag},
        )
        return {
            "keyword": clean_kw,
            "match_type": match_type_clean,
            "group": group,
            "status": "DUPLICATE",
            "is_valid": False,
            "is_duplicate": True,
            "duplicate_match": duplicate_entry,
            "diagnostic_info": diag,
            "target_sources_count": 0,
            "validation_id": val_id,
            "validation_duration_seconds": duration,
        }

    # 5. Target Sources Availability
    sources_data = load_sources()
    configured_sources = sources_data.get("urls", [])
    valid_source_ids = []
    if target_source_ids:
        all_ids = {s.get("id") for s in configured_sources if "id" in s}
        valid_source_ids = [sid for sid in target_source_ids if sid in all_ids]
    else:
        # Default targets all enabled sources
        valid_source_ids = [s.get("id") for s in configured_sources if s.get("enabled", True) and "id" in s]

    duration = round(time.time() - t0, 3)
    diag = {
        "code": "OK",
        "reason": f"Keyword '{clean_kw}' is valid and ready for monitoring.",
        "details": f"Syntax valid ({match_type_clean}), no duplicates found, {len(valid_source_ids)} active target sources available.",
        "recommendation": "Keyword is ready to be added to configuration.",
    }

    val_id = record_validation(
        validation_type="KEYWORD",
        target_identifier=clean_kw,
        target_name=group,
        status="PASS",
        failure_reason=None,
        diagnostic_code=diag["code"],
        duration_seconds=duration,
        payload={
            "match_type": match_type_clean,
            "group": group,
            "target_sources_count": len(valid_source_ids),
            "diagnostic": diag,
        },
    )

    return {
        "keyword": clean_kw,
        "match_type": match_type_clean,
        "group": group,
        "status": "PASS",
        "is_valid": True,
        "is_duplicate": False,
        "duplicate_match": None,
        "diagnostic_info": diag,
        "target_sources_count": len(valid_source_ids),
        "validation_id": val_id,
        "validation_duration_seconds": duration,
    }

