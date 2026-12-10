"""Background worker for periodic change-detection alert scanning."""

from __future__ import annotations

import asyncio
import logging

from geoint.modules.medium_resolution.alerts.evaluator import alert_scan_loop

logger = logging.getLogger(__name__)


async def start_alert_scanner() -> None:
    """Start the alert scanning background task."""
    logger.info("Starting background alert scanner worker...")
    asyncio.create_task(alert_scan_loop())

