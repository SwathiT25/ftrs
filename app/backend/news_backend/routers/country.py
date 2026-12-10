"""POST /api/country/coordinates."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends

from auth.deps import require_user

from ..schemas.country import (
    CoordinatesOut,
    CountryCoordinatesRequest,
    CountryCoordinatesResponse,
    CountryOut,
)
from ..services.country_extractor import extract_countries

logger = logging.getLogger("backend.country")
router = APIRouter(tags=["country"], dependencies=[Depends(require_user)])


@router.post("/api/country/coordinates", response_model=CountryCoordinatesResponse)
async def country_coordinates(request: CountryCoordinatesRequest) -> CountryCoordinatesResponse:
    mentions = extract_countries(request.content)
    logger.info("country extraction found=%d content_chars=%d", len(mentions), len(request.content))
    countries = [
        CountryOut(
            name=mention.name,
            display_name=mention.display_name,
            coordinates=CoordinatesOut(lat=mention.lat, lng=mention.lng),
            mention_count=mention.mention_count,
        )
        for mention in mentions
    ]
    return CountryCoordinatesResponse(count=len(countries), countries=countries)
