"""
Social Signal / Analytics API Router:
Exposes live endpoints for the 4 analytics tabs:
- Trending Topics
- Viral Posts
- Cross-Platform Spread
- Sentiment & Audience
"""
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query

from socialmon_backend.dependencies import get_current_user
from socialmon_backend.services import social_signal_service as sss

router = APIRouter(
    tags=["Social Analytics"],
    dependencies=[Depends(get_current_user)],
)


@router.get("/trending")
def get_trending(
    from_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    to_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    platforms: Optional[str] = Query(None, description="Comma-separated platforms"),
    grain: str = Query("theme", description="'theme' or 'subtopic'"),
    theme: Optional[str] = Query(None, description="Security theme filter"),
    subtopic: Optional[str] = Query(None, description="Subtopic filter (D0x.Txx)"),
    min_platforms: int = Query(0, description="Minimum platform presence"),
    limit: int = Query(25, ge=1, le=100),
    refresh: bool = Query(False, description="Bypass cache"),
):
    try:
        p_list = [p.strip() for p in platforms.split(",") if p.strip()] if platforms else None
        return sss.get_trending_topics(
            from_date=from_date,
            to_date=to_date,
            platforms=p_list,
            grain=grain,
            theme=theme,
            subtopic=subtopic,
            min_platforms=min_platforms,
            limit=limit,
            force_refresh=refresh,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch trending topics: {e}")


@router.get("/trending/search")
def search_trend(
    q: str = Query(..., min_length=2, description="Topic or keyword to search"),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    platforms: Optional[str] = Query(None),
    limit: int = Query(25, ge=1, le=100),
):
    try:
        p_list = [p.strip() for p in platforms.split(",") if p.strip()] if platforms else None
        return sss.search_topic_trend(
            query=q,
            from_date=from_date,
            to_date=to_date,
            platforms=p_list,
            limit_posts=limit,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to search topic trend: {e}")


@router.get("/viral")
def get_viral(
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    platforms: Optional[str] = Query(None),
    theme: Optional[str] = Query(None),
    subtopic: Optional[str] = Query(None),
    include_not_relevant: bool = Query(False),
    include_needs_review: bool = Query(False),
    rank_by: str = Query("views", description="'views' or 'virality'"),
    order: str = Query("biggest", description="'biggest', 'amplified', or 'efficient'"),
    floor: str = Query("top10", description="'top10', 'median', or 'off'"),
    threshold: str = Query("all", description="'viral' or 'all'"),
    retweets: str = Query("include", description="'include' or 'hide'"),
    per_platform: int = Query(0, ge=0, le=10),
    q: Optional[str] = Query(None),
    limit: int = Query(30, ge=1, le=100),
    refresh: bool = Query(False),
):
    try:
        p_list = [p.strip() for p in platforms.split(",") if p.strip()] if platforms else None
        return sss.get_viral_posts(
            from_date=from_date,
            to_date=to_date,
            platforms=p_list,
            theme=theme,
            subtopic=subtopic,
            include_not_relevant=include_not_relevant,
            include_needs_review=include_needs_review,
            rank_by=rank_by,
            order=order,
            floor=floor,
            threshold=threshold,
            retweets=retweets,
            per_platform=per_platform,
            q=q,
            limit=limit,
            force_refresh=refresh,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch viral posts: {e}")


@router.get("/spread")
def get_spread(
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    platforms: Optional[str] = Query(None),
    sub_type: str = Query("stories", description="'stories' (same text), 'links', or 'events' (semantic)"),
    hide_same_publisher: bool = Query(True, description="Hide single-publisher syndication"),
    limit: int = Query(50, ge=1, le=200),
    refresh: bool = Query(False),
):
    try:
        p_list = [p.strip() for p in platforms.split(",") if p.strip()] if platforms else None
        return sss.get_cross_platform_spread(
            from_date=from_date,
            to_date=to_date,
            platforms=p_list,
            sub_type=sub_type,
            hide_same_publisher=hide_same_publisher,
            limit=limit,
            force_refresh=refresh,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch cross-platform spread: {e}")


@router.get("/sentiment")
def get_sentiment(
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    platforms: Optional[str] = Query(None),
    theme: Optional[str] = Query(None),
    subtopic: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    view_type: str = Query("post", description="'post' (post tone) or 'aud' (audience reaction)"),
    min_scored: int = Query(5, ge=1),
    refresh: bool = Query(False),
):
    try:
        p_list = [p.strip() for p in platforms.split(",") if p.strip()] if platforms else None
        return sss.get_sentiment_audience(
            from_date=from_date,
            to_date=to_date,
            platforms=p_list,
            theme=theme,
            subtopic=subtopic,
            search=search,
            view_type=view_type,
            min_scored=min_scored,
            force_refresh=refresh,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch sentiment analytics: {e}")


@router.get("/drill")
def drilldown(
    view: str = Query(..., description="'topic', 'platform', 'story', 'post', 'audience', or 'all'"),
    key: str = Query(..., description="Topic name, platform name, story id, or post uid"),
    from_date: Optional[str] = Query(None),
    to_date: Optional[str] = Query(None),
    platform: Optional[str] = Query(None),
    sentiment: Optional[str] = Query(None, description="'pos', 'neu', 'neg'"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    try:
        return sss.get_drilldown_posts(
            view=view,
            key=key,
            from_date=from_date,
            to_date=to_date,
            platform=platform,
            sentiment=sentiment,
            limit=limit,
            offset=offset,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to drill down: {e}")


@router.get("/analytics-pipeline/status")
def analytics_pipeline_status():
    """Return latest run status and live PostgreSQL freshness for analytics tables (read-only in app zone)."""
    try:
        from sqlalchemy import text
        from socialmon_backend.database import engine

        tables = [
            "post_enrichment",
            "comment_enrichment",
            "metrics_daily",
            "audience_metrics_daily",
            "cross_platform_stories",
            "cross_platform_url_links",
            "cross_platform_semantic_events",
            "entity_tracking_summary",
            "entity_aggregate_rollup",
            "entity_risk_profiles",
        ]
        counts = {}
        latest_runs = []
        with engine.connect() as conn:
            for tbl in tables:
                try:
                    c = conn.execute(text(f"SELECT COUNT(*) FROM public.{tbl}")).scalar()
                    counts[tbl] = int(c or 0)
                except Exception:
                    counts[tbl] = None
            try:
                rows = conn.execute(
                    text(
                        """
                        SELECT stage, status, rows_affected, duration_sec, started_at, finished_at, error_message
                        FROM public.analytics_pipeline_runs
                        ORDER BY started_at DESC
                        LIMIT 20
                        """
                    )
                ).fetchall()
                latest_runs = [
                    {
                        "stage": r[0],
                        "status": r[1],
                        "rows_affected": r[2],
                        "duration_sec": r[3],
                        "started_at": str(r[4]) if r[4] else None,
                        "finished_at": str(r[5]) if r[5] else None,
                        "error_message": r[6],
                    }
                    for r in rows
                ]
            except Exception:
                latest_runs = []
        return {
            "mode": "processing_zone",
            "owner": "processing/social_analytics (processing/feeds.yaml)",
            "table_counts": counts,
            "recent_runs": latest_runs,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch pipeline status: {e}")


@router.post("/analytics-pipeline/run")
def trigger_analytics_pipeline(
    stage: Optional[str] = Query(
        None,
        description="Optional single stage: posts, comments, metrics, cross_platform, entities, risk (omit for all)",
    ),
    full_entities: bool = Query(False, description="Full rebuild of entity_tracking_summary"),
):
    """Analytics preprocessing is owned by the processing zone (processing/social_analytics) in v2/gpu-deploy."""
    return {
        "status": "managed_by_processing_zone",
        "requested_stage": stage or "all",
        "full_entities": full_entities,
        "message": (
            "In Fortress v2, social analytics preprocessing runs in the isolated processing zone "
            "(processing/jobs/social_analytics.sh via processing/feeds.yaml), not inside the app API."
        ),
    }
