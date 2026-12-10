"""Live News/Social entitlement checks for the unified-chat surface."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from auth.user_store import user_store
from .contracts import ChatMode

logger = logging.getLogger(__name__)
_permission_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="unified-chat-permissions"
)
_permission_slots = threading.BoundedSemaphore(8)


def _finish_permission_work(future: concurrent.futures.Future[Any]) -> None:
    try:
        future.exception()
    except (asyncio.CancelledError, Exception):
        pass
    finally:
        _permission_slots.release()


async def _permission_read(user_id: Any, role: Any, module: str, timeout_seconds: float) -> Any:
    if not _permission_slots.acquire(blocking=False):
        raise RuntimeError("module permission lookup capacity is full")
    loop = asyncio.get_running_loop()
    try:
        worker_future = _permission_executor.submit(
            user_store.is_user_module_allowed,
            user_id, role, module,
        )
    except Exception:
        _permission_slots.release()
        raise
    # Release capacity in the concurrent-future callback, not the event loop:
    # if a request is cancelled while the sync lookup is running, the permit
    # remains held until that worker exits, even if its loop has closed.
    worker_future.add_done_callback(_finish_permission_work)
    future = asyncio.wrap_future(worker_future, loop=loop)
    try:
        return await asyncio.wait_for(asyncio.shield(future), timeout=max(0.001, min(timeout_seconds, 3.0)))
    except (asyncio.TimeoutError, asyncio.CancelledError):
        worker_future.cancel()
        raise


@dataclass(frozen=True)
class Entitlements:
    news: bool
    social: bool

    @property
    def allowed_sources(self) -> frozenset[str]:
        return frozenset(source for source, allowed in (("news", self.news), ("social", self.social)) if allowed)


async def current_entitlements(user: dict[str, Any], *, timeout_seconds: float = 3.0) -> Entitlements:
    """Resolve both module permissions live; lookup failures fail closed."""
    user_id, role = user.get("id"), user.get("role")
    try:
        news, social = await asyncio.wait_for(
            asyncio.gather(
                _permission_read(user_id, role, "news-media", timeout_seconds),
                _permission_read(user_id, role, "social-media", timeout_seconds),
            ),
            timeout=max(0.001, min(float(timeout_seconds), 3.0)),
        )
    except Exception as exc:  # noqa: BLE001 - permission storage is a fail-closed boundary
        logger.warning("Unified-chat module permission lookup failed", exc_info=True)
        raise HTTPException(
            status_code=503,
            detail={"error": "module_permissions_unavailable", "detail": "Module permissions are unavailable. Retry later."},
        ) from exc
    if news is not True and news is not False or social is not True and social is not False:
        raise HTTPException(status_code=503, detail={"error": "module_permissions_unavailable"})
    return Entitlements(news=bool(news), social=bool(social))


def available_modes(entitlements: Entitlements, *, hybrid_enabled: bool) -> list[str]:
    modes = [mode for mode, allowed in (("news", entitlements.news), ("social", entitlements.social)) if allowed]
    if hybrid_enabled and entitlements.news and entitlements.social:
        modes.append("hybrid")
    return modes


def select_mode(
    requested: ChatMode | None,
    entitlements: Entitlements,
    *,
    hybrid_enabled: bool,
) -> tuple[ChatMode, dict[str, str]]:
    """Authorize the requested mode before any repository or source access."""
    allowed = available_modes(entitlements, hybrid_enabled=hybrid_enabled)
    if requested is not None:
        if requested.value not in allowed:
            raise HTTPException(status_code=403, detail={"error": "mode_forbidden", "detail": "You are not authorized for the requested chat mode."})
        return requested, {"requested": requested.value, "selected": requested.value, "reason": "explicit"}
    if not allowed:
        raise HTTPException(status_code=403, detail={"error": "no_allowed_chat_mode"})
    if "hybrid" in allowed:
        selected, reason = ChatMode.HYBRID, "eligible_for_both_sources"
    elif "news" in allowed:
        selected, reason = ChatMode.NEWS, "allowed_default_news"
    else:
        selected, reason = ChatMode.SOCIAL, "allowed_default_social"
    return selected, {"requested": "default", "selected": selected.value, "reason": reason}
