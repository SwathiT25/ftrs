"""HTTP routes (thin handlers). The logic lives in geoint.modules.medium_resolution.trend_analysis.series."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query
from typing import Any, Literal, Optional
from starlette.concurrency import run_in_threadpool
from geoint.modules.medium_resolution.trend_analysis import series as svc
from geoint.modules.medium_resolution.trend_analysis.series import LocationInfo, TrendAnalysisResponse, TrendDataPoint, TrendTimelineFrame, TrendTimelineResponse

router = APIRouter(prefix="/trend", tags=["trend-analysis"])

@router.get("/locations", response_model=list[LocationInfo])
async def get_locations():
    """Get all available locations for region selection."""
    try:
        conn = svc.connect_duckdb(svc.MOSAIC_DB_PATH)
        result = conn.execute("""
            SELECT 
                location_id,
                location_name,
                center_lat,
                center_lon
            FROM locations
            ORDER BY location_name
        """).fetchall()
        
        conn.close()
        merged = {
            int(row[0]): LocationInfo(
                location_id=int(row[0]),
                location_name=str(row[1]),
                center_lat=float(row[2]),
                center_lon=float(row[3]),
            )
            for row in result
            if row[2] is not None and row[3] is not None
        }
        for source in ("historical", "live"):
            for row in svc.catalog_locations(source):
                if row["center_lat"] is None or row["center_lon"] is None:
                    continue
                merged.setdefault(
                    int(row["location_id"]),
                    LocationInfo(
                        location_id=int(row["location_id"]),
                        location_name=str(row["location_name"]),
                        center_lat=float(row["center_lat"]),
                        center_lon=float(row["center_lon"]),
                    ),
                )
        return sorted((v for v in merged.values() if svc._scope.location_visible(v.location_id)), key=lambda item: item.location_name.lower())
    except Exception as e:
        svc.logger.error(f"Error fetching locations: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/analyze", response_model=TrendAnalysisResponse)
async def analyze_trend(
    location_id: int = Query(..., description="Location ID"),
    days_back: int = Query(90, description="Number of days to analyze (7/30/90/365)"),
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD), overrides days_back"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
    min_changepoints: int = Query(1, description="Minimum number of changepoints to detect"),
):
    """
    Analyze trend data for a location over a time period.
    
    Returns:
    - Trend data points (date, changed area %)
    - Detected changepoints using PELT
    - Metadata about the analysis
    """
    if not svc._scope.location_visible(location_id):
        raise HTTPException(status_code=404, detail=f"Location {location_id} not found")   # same text as a genuinely missing location
    try:
        conn = svc.connect_duckdb(svc.MOSAIC_DB_PATH)
        
        # Get location info
        location = conn.execute(
            "SELECT location_name FROM locations WHERE location_id = ?",
            [location_id]
        ).fetchone()
        
        if not location:
            fallback = next(
                (
                    row for source in ("historical", "live")
                    for row in svc.catalog_locations(source)
                    if int(row["location_id"]) == int(location_id)
                ),
                None,
            )
            if not fallback:
                raise HTTPException(status_code=404, detail=f"Location {location_id} not found")
            location_name = str(fallback["location_name"])
        else:
            location_name = str(location[0])
        
        # Determine date range
        if end_date:
            end_dt = svc.datetime.fromisoformat(end_date)
        else:
            end_dt = svc.datetime.now()
        
        if start_date:
            start_dt = svc.datetime.fromisoformat(start_date)
        else:
            start_dt = end_dt - svc.timedelta(days=days_back)
        
        # One source: the canonical change store (``change_runs``), where scans, chatbot answers and the migrated annotations all live.
        results_by_date, roi_total_area = svc._canonical_series(conn, location_id, start_dt.date(), end_dt.date())
        # Two comparisons that end on the same day overlap (a wide one and a daily one): adding their areas counts the overlap twice. Where the
        # day's polygons are stored, use the area of their union, the same figure the map shows (the polygons are cached per database state).
        try:
            _daily, _cum, union_areas, _cum_areas, _counts = svc._cached_geometry_series(conn, location_id, start_dt.date())
            for day, bucket in results_by_date.items():
                union_area = float(union_areas.get(day) or 0.0)
                if union_area > 0:
                    bucket[0] = union_area
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001 - without polygon support the run figures stay as they are
            svc.logger.warning("Could not use the polygon union for the trend of location %s", location_id, exc_info=True)
        conn.close()
        live_percent_by_date: dict[str, float] = {}

        # Process results into trend data
        data_points = []
        changed_areas = []
        dates = []
        
        for date_str in sorted(results_by_date):
            changed_area_sq_m = results_by_date[date_str][0]
            change_count = int(results_by_date[date_str][1])
            
            # Always divide by the region's true total area (not this date's
            # own mosaic coverage), so percentages are comparable across dates.
            changed_area_percent = (
                (changed_area_sq_m / roi_total_area * 100)
                if roi_total_area > 0
                else live_percent_by_date.get(date_str, 0.0)
            )
            
            data_points.append(TrendDataPoint(
                date=date_str,
                changed_area_percent=changed_area_percent,
                changed_area_sq_m=changed_area_sq_m,
                change_count=change_count
            ))
            
            changed_areas.append(changed_area_percent)
            dates.append(date_str)
        
        # Detect breaks using the observed series.  The helper scales PELT's
        # penalty to these small percentage values and has a deterministic
        # fallback, so a valid non-flat series is not silently reported as 0.
        changepoints = svc._detect_changepoints(changed_areas, dates, min_changepoints)
        
        has_data = len(data_points) > 0
        message = ""
        if not has_data:
            message = "No change detection data available for the selected period"
        
        return TrendAnalysisResponse(
            location_id=location_id,
            location_name=location_name,
            start_date=start_dt.date().isoformat(),
            end_date=end_dt.date().isoformat(),
            data_points=data_points,
            changepoints=changepoints,
            has_data=has_data,
            total_area_sq_m=roi_total_area,
            message=message
        )
    
    except HTTPException:
        raise
    except Exception as e:
        svc.logger.error(f"Error in trend analysis: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/timeline", response_model=TrendTimelineResponse)
async def get_trend_timeline(
    location_id: int = Query(..., description="Location ID"),
    days_back: int = Query(365, ge=1, le=3650, description="Number of days to analyze"),
    start_date: Optional[str] = Query(None, description="Start date (YYYY-MM-DD)"),
    end_date: Optional[str] = Query(None, description="End date (YYYY-MM-DD)"),
):
    """Return real imagery frames plus daily and cumulative change metrics."""
    if not svc._scope.location_visible(location_id):
        raise HTTPException(status_code=404, detail=f"Location {location_id} not found")
    start_dt, end_dt = svc._timeline_period(days_back, start_date, end_date)
    analysis = await analyze_trend(
        location_id=location_id,
        days_back=days_back,
        start_date=start_dt.date().isoformat(),
        end_date=end_dt.date().isoformat(),
        min_changepoints=1,
    )

    conn = svc.connect_duckdb(svc.MOSAIC_DB_PATH)
    try:
        location = conn.execute(
            "SELECT location_name FROM locations WHERE location_id = ?",
            [location_id],
        ).fetchone()
        if not location:
            raise HTTPException(status_code=404, detail=f"Location {location_id} not found")
        # Every picture of the place: the historical ones and the live ones (a place added on the screen has no row in ``mosaics``, only in the live
        # catalogue, which ``geoint_mosaics`` includes). Which earlier picture each one was compared with comes from the canonical runs.
        pictures = conn.execute(
            """SELECT mosaic_id, mosaic_no, CAST(acquisition_date AS VARCHAR) FROM geoint_mosaics
                WHERE location_id = ? AND (mosaic_id < 0 OR COALESCE(mosaic_no, 1) > 0) AND acquisition_date IS NOT NULL
                ORDER BY acquisition_date, mosaic_id""",
            [location_id],
        ).fetchall()
        picture_by_date: dict[str, tuple[Any, Any]] = {}
        for pid, pno, pday in pictures:
            picture_by_date.setdefault(str(pday), (pid, pno))
        before_by_after: dict[str, str] = {}
        for after_day, before_day in conn.execute(
            f"""SELECT CAST(after_date AS VARCHAR), CAST(before_date AS VARCHAR) FROM ({svc._CURRENT_RUNS_SQL})
                 WHERE before_date IS NOT NULL ORDER BY after_date, created_at DESC NULLS LAST""",
            [location_id, start_dt.date(), end_dt.date()],
        ).fetchall():
            before_by_after.setdefault(str(after_day), str(before_day))
        rows = []
        for pid, pno, pday in pictures:
            if not (start_dt.date().isoformat() <= str(pday) <= end_dt.date().isoformat()):
                continue
            before_day = before_by_after.get(str(pday))
            before = picture_by_date.get(before_day) if before_day else None
            rows.append((pid, pno, pday, before[0] if before else None, before[1] if before else None, before_day if before else None))
        daily, _cumulative, daily_areas, cumulative_areas, daily_counts = svc._cached_geometry_series(
            conn, location_id, start_dt.date()
        )
    finally:
        conn.close()

    # One playable observation per calendar day. A catalogue can contain
    # several tiles/mosaics for the same acquisition date; repeating that date
    # made the minimap jump through duplicate frames and reported misleading
    # zero-change groups. Keep the first catalogue mosaic for that day while
    # the geometry/metrics remain date-unioned below.
    observation_rows = []
    seen_dates: set[str] = set()
    previous_observation: tuple[Any, Any, str] | None = None
    for row in rows:
        date_key = str(row[2])
        if date_key in seen_dates:
            continue
        seen_dates.add(date_key)
        before_mosaic_id = row[3]
        before_mosaic_no = row[4]
        before_date = str(row[5]) if row[5] is not None else None
        before_source = "detected_pair" if before_mosaic_id is not None else "none"
        # A catalogue date can exist without a recorded change run. Keep the
        # timeline usable by comparing it with the immediately preceding
        # observation, but expose that it is a fallback rather than claiming
        # it was the model's exact comparison pair.
        if before_mosaic_id is None and previous_observation is not None:
            before_mosaic_id, before_mosaic_no, before_date = previous_observation
            before_source = "previous_observation"
        observation_rows.append((row[0], row[1], date_key, before_mosaic_id, before_mosaic_no, before_date, before_source))
        previous_observation = (row[0], row[1], date_key)

    daily_by_date = {point.date: point for point in analysis.data_points}
    frames: list[TrendTimelineFrame] = []
    last_cumulative_area = 0.0
    for mosaic_id, mosaic_no, date_key, before_mosaic_id, before_mosaic_no, before_date, before_source in observation_rows:
        daily_geometry = daily.get(date_key)
        daily_area = float(daily_areas.get(date_key, 0.0)) if daily_geometry is not None else 0.0
        last_cumulative_area = max(last_cumulative_area, float(cumulative_areas.get(date_key, last_cumulative_area)))
        frames.append(
            TrendTimelineFrame(
                mosaic_id=str(mosaic_id) if int(mosaic_id) < 0 else int(mosaic_id),
                mosaic_no=int(mosaic_no) if mosaic_no is not None else None,
                date=date_key,
                before_mosaic_id=(str(before_mosaic_id) if int(before_mosaic_id) < 0 else int(before_mosaic_id)) if before_mosaic_id is not None else None,
                before_mosaic_no=int(before_mosaic_no) if before_mosaic_no is not None else None,
                before_date=before_date,
                before_source=before_source,
                daily_change_area_sq_m=daily_area,
                daily_change_percent=(daily_area / analysis.total_area_sq_m * 100.0) if analysis.total_area_sq_m else 0.0,
                cumulative_change_area_sq_m=last_cumulative_area,
                cumulative_change_percent=(last_cumulative_area / analysis.total_area_sq_m * 100.0) if analysis.total_area_sq_m else 0.0,
                # Geometry is the source of truth for what the user can see.
                # Some older rows have a stale/zero change-count even though
                # a valid stored polygon is available for that date.
                change_count=int(daily_counts.get(date_key, daily_by_date.get(date_key).change_count if date_key in daily_by_date else 0)),
                has_change=daily_geometry is not None,
            )
        )

    return TrendTimelineResponse(
        location_id=location_id,
        location_name=analysis.location_name,
        start_date=analysis.start_date,
        end_date=analysis.end_date,
        total_area_sq_m=analysis.total_area_sq_m,
        frames=frames,
        changepoints=analysis.changepoints,
        has_data=bool(frames),
        message="" if frames else "No imagery available for the selected period",
    )


@router.get("/timeline/geometry")
async def get_trend_timeline_geometry(
    location_id: int = Query(..., description="Location ID"),
    date_value: str = Query(..., alias="date", description="Selected observation date (YYYY-MM-DD)"),
    mode: Literal["progressive", "cumulative", "both"] = Query("progressive"),
    start_date: Optional[str] = Query(None, description="Start of the analysed period (YYYY-MM-DD); defaults to all history"),
):
    """Return the selected observation's daily and/or cumulative change overlay as GeoJSON.

    ``mode=both`` returns one collection whose features carry ``properties.mode``
    (``progressive`` = new change on that day, ``cumulative`` = unique footprint to date).
    """
    if not svc._scope.location_visible(location_id):
        raise HTTPException(status_code=404, detail=f"Location {location_id} not found")
    try:
        selected = svc.datetime.fromisoformat(date_value).date()
        start = svc.datetime.fromisoformat(start_date).date() if start_date else svc._SERIES_EPOCH
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Dates must use YYYY-MM-DD internally") from exc
    return await run_in_threadpool(svc._trend_geometry_payload, location_id, selected, selected.isoformat(), mode, start)


@router.get("/status")
async def trend_analysis_status():
    """Check if trend analysis is available."""
    return {
        "available": True,
        "pelt_enabled": svc.HAS_RUPTURES,
        "message": "Trend analysis module is ready" if svc.HAS_RUPTURES else "PELT changepoint detection unavailable"
    }
