"""Health check probe endpoints."""
from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@router.get("/api/v1/health")
async def health_v1() -> dict:
    return {"status": "ok"}
