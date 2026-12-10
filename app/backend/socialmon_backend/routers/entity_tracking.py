from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services import entity_tracking_service as et_service

router = APIRouter(
    tags=["Entity Tracking"],
    dependencies=[Depends(get_current_user)],
)


class EntitySearchRequest(BaseModel):
    category: Optional[str] = None
    subcategory: Optional[str] = None
    search: Optional[str] = ""
    from_date: Optional[str] = ""
    to_date: Optional[str] = ""
    platforms: Optional[List[str]] = None
    page: int = 1
    page_size: int = 50


@router.get("/taxonomy")
def get_taxonomy():
    """Return the 4-category taxonomy with subcategory metadata."""
    try:
        return et_service.get_taxonomy()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch taxonomy: {str(e)}")


@router.get("/overview")
def get_overview(
    from_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    to_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    platforms: Optional[str] = Query(None, description="Comma-separated platform table names"),
    limit: int = Query(7, ge=1, le=50, description="Top entities limit per category"),
    refresh: bool = Query(False, description="Bypass cache and recalculate"),
):
    """
    Returns top entities in PERSON, LOCATION, ORGANIZATION, EVENT categories,
    defaulting to top 7 per category, filtered dynamically by date range and platforms.
    """
    try:
        platform_list = [p.strip() for p in platforms.split(",") if p.strip()] if platforms else None
        return et_service.get_entity_overview(
            from_date=from_date or None,
            to_date=to_date or None,
            platforms=platform_list,
            limit=limit,
            force_refresh=refresh,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch entity overview: {str(e)}")


@router.post("/query")
def query_entities(req: EntitySearchRequest):
    """
    Search and filter entities by category, subcategory, date interval, and search query.
    Enforces minimum 3 characters and confidence >= 0.40.
    """
    try:
        return et_service.query_entities(
            category=req.category,
            subcategory=req.subcategory,
            search=req.search,
            from_date=req.from_date,
            to_date=req.to_date,
            platforms=req.platforms,
            page=req.page,
            page_size=req.page_size,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to query entities: {str(e)}")


@router.get("/posts")
def get_entity_posts(
    entity: str = Query(..., description="Entity name to inspect"),
    platform: Optional[str] = Query(None, description="Platform table name"),
    limit: int = Query(15, ge=1, le=50),
):
    """
    Fetches real social media posts mentioning the given entity.
    """
    try:
        return et_service.get_entity_posts(
            entity_name=entity,
            platform=platform,
            limit=limit,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch entity posts: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# RISK PROFILING (UN Rabat Threat Scoring — socialmon_backend.analytics_pipeline.risk_profiling)
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/risk-profile")
def get_risk_profile(
    entity: str = Query(..., description="Entity name"),
    category: Optional[str] = Query("PERSON"),
    subcategory: Optional[str] = Query(None),
):
    """
    Evaluates UN Rabat threat rubric, semantic directionality (Target vs Speaker),
    and risk posture for an entity across live post intelligence.
    """
    try:
        return et_service.compute_entity_risk_profile(
            entity_name=entity,
            category=category,
            subcategory=subcategory,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to compute risk profile: {str(e)}")


class SeverityChallengeRequest(BaseModel):
    entity_name: str
    proposed_severity: str  # CRITICAL, HIGH, MEDIUM, LOW
    reason: str
    category: Optional[str] = None
    user_id: str = "analyst"
    apply_immediately: bool = False


@router.get("/risk-feed")
def get_risk_feed(
    category: Optional[str] = Query(None),
    severity: Optional[str] = Query("ALL_RISK", description="ALL_RISK, CRITICAL, HIGH, MEDIUM, LOW"),
    search: Optional[str] = Query(None),
    window_days: int = Query(7, ge=1, le=90),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    refresh: bool = Query(False),
):
    """
    Returns rolling window threat risk profiles for the Risk Profiling tab.
    By default filters to CRITICAL, HIGH, and MEDIUM postures.
    """
    try:
        return et_service.get_risk_profiles_feed(
            category=category,
            severity=severity,
            search=search,
            window_days=window_days,
            from_date=from_date,
            to_date=to_date,
            page=page,
            page_size=page_size,
            refresh=refresh,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch risk profiles feed: {str(e)}")


@router.post("/risk-challenge")
def challenge_severity(
    req: SeverityChallengeRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Challenges or adjusts an entity's evaluated threat posture.
    Admins can apply immediately; regular users submit for review.
    """
    try:
        is_admin = current_user.get("role") == "admin"
        caller_id = current_user.get("email") or current_user.get("username") or req.user_id
        res = et_service.challenge_entity_severity(
            entity_name=req.entity_name,
            proposed_severity=req.proposed_severity,
            reason=req.reason,
            category=req.category,
            user_id=caller_id,
            apply_immediately=req.apply_immediately and is_admin,
        )
        if isinstance(res, dict) and res.get("status") == "already_verified":
            raise HTTPException(status_code=400, detail=res.get("message", "This entity has already been verified and locked by admin review."))
        return res
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to submit severity challenge: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# USER WATCHLIST (Interest of Entity)
# ─────────────────────────────────────────────────────────────────────────────

class AddWatchlistRequest(BaseModel):
    entity_name: str
    category: Optional[str] = None
    subcategory: Optional[str] = None
    notes: Optional[str] = None
    is_custom: bool = False
    user_id: str = "analyst"


@router.get("/watchlist")
def get_watchlist(
    user_id: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Returns the user's personal tracked watchlist with live statistics and risk profiles."""
    try:
        resolved_uid = current_user.get("email") or current_user.get("username") or user_id or "analyst"
        return et_service.get_user_watchlist(user_id=resolved_uid)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch watchlist: {str(e)}")


@router.post("/watchlist")
def add_to_watchlist(
    req: AddWatchlistRequest,
    current_user: dict = Depends(get_current_user),
):
    """Adds or pins an entity to the user's watchlist."""
    try:
        resolved_uid = current_user.get("email") or current_user.get("username") or req.user_id or "analyst"
        return et_service.add_to_watchlist(
            entity_name=req.entity_name,
            category=req.category,
            subcategory=req.subcategory,
            notes=req.notes,
            is_custom=req.is_custom,
            user_id=resolved_uid,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to add to watchlist: {str(e)}")


@router.delete("/watchlist/{entity_name}")
def delete_from_watchlist(
    entity_name: str,
    user_id: Optional[str] = Query(None),
    current_user: dict = Depends(get_current_user),
):
    """Removes an entity from the user's watchlist."""
    try:
        resolved_uid = current_user.get("email") or current_user.get("username") or user_id or "analyst"
        success = et_service.remove_from_watchlist(entity_name=entity_name, user_id=resolved_uid)
        return {"status": "success", "removed": success}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to remove from watchlist: {str(e)}")


# ─────────────────────────────────────────────────────────────────────────────
# DATA QUALITY, USER REPORTING & ADMIN CORRECTIONS
# ─────────────────────────────────────────────────────────────────────────────

class FeedbackRequest(BaseModel):
    entity_name: str
    feedback_type: str = "wrong_entity"  # wrong_entity, false_positive_mention, incorrect_category, spelling_typo
    user_comment: Optional[str] = None
    category: Optional[str] = None
    subcategory: Optional[str] = None
    platform: Optional[str] = None
    post_id: Optional[str] = None
    reported_by: str = "analyst"
    corrected_category: Optional[str] = None
    corrected_subcategory: Optional[str] = None
    apply_immediately: bool = False


class ReviewReportRequest(BaseModel):
    report_id: int
    action: str  # approve_removal, correct, reject
    admin_notes: Optional[str] = None
    corrected_entity_name: Optional[str] = None
    corrected_category: Optional[str] = None
    corrected_subcategory: Optional[str] = None
    reviewed_by: str = "admin"


@router.post("/feedback")
def submit_feedback(
    req: FeedbackRequest,
    current_user: dict = Depends(get_current_user),
):
    """Submit a report flagging an inaccurate or wrongly collected entity, with optional category reclassification."""
    try:
        is_admin = current_user.get("role") == "admin"
        caller_id = current_user.get("email") or current_user.get("username") or req.reported_by
        res = et_service.submit_entity_feedback(
            entity_name=req.entity_name,
            feedback_type=req.feedback_type,
            user_comment=req.user_comment,
            category=req.category,
            subcategory=req.subcategory,
            platform=req.platform,
            post_id=req.post_id,
            reported_by=caller_id,
            corrected_category=req.corrected_category,
            corrected_subcategory=req.corrected_subcategory,
            apply_immediately=req.apply_immediately and is_admin,
        )
        if isinstance(res, dict) and res.get("status") == "already_verified":
            raise HTTPException(status_code=400, detail=res.get("message", "This entity has already been verified and locked by admin review."))
        return res
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to submit feedback: {str(e)}")


@router.get("/admin/reports")
def get_admin_reports(
    status: Optional[str] = Query(None, description="Filter by pending, approved_removed, corrected, rejected"),
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
):
    """Retrieves entity quality feedback reports. Regular users only see their own submissions; admins see all."""
    try:
        user_filter = None
        if current_user.get("role") != "admin":
            user_filter = current_user.get("email") or current_user.get("username")
        return et_service.get_admin_reports(status=status, limit=limit, user_filter=user_filter)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch admin reports: {str(e)}")


@router.post("/admin/review")
def review_report(
    req: ReviewReportRequest,
    current_user: dict = Depends(get_current_user),
):
    """Admin resolution on an entity report (suppression, reclassification, or rejection). Strictly admin only."""
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Only administrators can approve or reject audit reports.")
    try:
        reviewer_id = current_user.get("email") or current_user.get("username") or req.reviewed_by
        return et_service.review_admin_report(
            report_id=req.report_id,
            action=req.action,
            admin_notes=req.admin_notes,
            corrected_entity_name=req.corrected_entity_name,
            corrected_category=req.corrected_category,
            corrected_subcategory=req.corrected_subcategory,
            reviewed_by=reviewer_id,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to process admin review: {str(e)}")


@router.get("/history/{entity_name}")
def get_entity_history(
    entity_name: str,
    current_user: dict = Depends(get_current_user),
):
    """Retrieves chronological audit and verification history for a specific entity."""
    try:
        return {
            "entity_name": entity_name,
            "history": et_service.get_entity_verification_history(entity_name)
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch entity verification history: {str(e)}")
