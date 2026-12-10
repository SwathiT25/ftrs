"""FastAPI child app for analyst feedback.

Two endpoints under ``/api/feedback``:

  * ``POST`` -- any authenticated account submits name / issue / rating.
  * ``GET``  -- admin only, the submitted rows newest-first.

Authentication reuses ``backend/auth/deps.py`` rather than introducing a second
scheme: the same bearer token that guards ``/api/query`` and ``/api/chat`` guards
these, and ``require_feedback_admin`` is that gate plus the one full-access
Feedback account. That is also
where the submitter's identity comes from -- the client cannot claim to be
somebody else, because the ``name`` field it sends is stored separately from the
account the token resolves to.

Error bodies follow the platform's ``{"error": slug, "detail": ...}`` shape.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from auth.deps import require_user

from . import auto_status_scheduler, notifier, store
from .customer_routes import require_feedback_admin, router as customer_router
from .schemas import FeedbackAck, FeedbackIn, FeedbackOut

logger = logging.getLogger("backend.feedback")

router = APIRouter(prefix="/api/feedback", tags=["feedback"])


@router.post("", response_model=FeedbackAck, status_code=201)
async def submit_feedback(
    payload: FeedbackIn,
    user: dict = Depends(require_user),
) -> FeedbackAck:
    name = user.get("full_name") or user.get("username") or ""
    answer_payload = [
        {
            "question_id": entry.question_id,
            "answer": entry.answer,
            "value": entry.value,
        }
        for entry in payload.answers
    ]
    try:
        new_id, saved_answers = await asyncio.to_thread(
            store.create,
            # The form no longer asks for a name. The account the token resolves
            # to is the only attribution that was ever trustworthy, so the
            # NOT NULL column takes it rather than free text the submitter could
            # have filled in on anyone's behalf.
            name=name,
            page=payload.page,
            has_issue=payload.has_issue,
            issue=payload.issue,
            screenshot=payload.screenshot,
            submitted_by_user_id=user.get("id"),
            submitted_by_username=user.get("username") or "",
            answers=answer_payload,
        )
    except Exception as exc:
        from .customer_store import FeedbackError

        if isinstance(exc, FeedbackError):
            raise HTTPException(
                status_code=exc.status_code,
                detail={"error": "bad_request", "detail": exc.detail},
            ) from exc
        logger.exception("feedback insert failed")
        raise HTTPException(
            status_code=503,
            detail={
                "error": "service_unavailable",
                "detail": "Could not save feedback. Check the server logs.",
            },
        ) from exc
    logger.info("feedback saved id=%s by=%s answers=%s", new_id, user.get("username"), len(saved_answers))

    # Best-effort, after the row is already committed -- a dead or unconfigured
    # mail server must never turn a saved submission into a failed request.
    try:
        await asyncio.to_thread(notifier.send_feedback_email, {
            "name": name,
            "submitted_by_username": user.get("username") or "",
            "page": payload.page,
            "has_screenshot": bool(payload.screenshot),
            "has_issue": payload.has_issue,
            "issue": payload.issue,
            "answers": saved_answers,
        })
    except Exception:
        logger.exception("feedback notification email failed (submission id=%s already saved)", new_id)

    return FeedbackAck(id=new_id)


@router.get("", response_model=list[FeedbackOut])
async def list_feedback(
    limit: int = Query(100, ge=1, le=store.MAX_LIST_LIMIT),
    offset: int = Query(0, ge=0),
    search: str = Query("", max_length=200),
    _admin: dict = Depends(require_feedback_admin),
) -> list[FeedbackOut]:
    try:
        rows = await asyncio.to_thread(store.list_recent, limit, offset, search)
    except Exception as exc:
        logger.exception("feedback list failed")
        raise HTTPException(
            status_code=503,
            detail={
                "error": "service_unavailable",
                "detail": "Could not read feedback. Check the server logs.",
            },
        ) from exc
    return [FeedbackOut(**row) for row in rows]


@router.get("/surveys")
async def list_surveys(
    search: str | None = None,
    username: str | None = None,
    usernames: list[str] | None = Query(None),
    module: str | None = None,
    modules: list[str] | None = Query(None),
    date_from: str | None = None,
    date_to: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    user: dict = Depends(require_user),
):
    """App Survey submissions. A user sees only their own; an admin sees every row."""
    from .customer_store import FeedbackError, _parse_date

    def _run():
        if date_from and date_to:
            start = _parse_date(date_from)
            end = _parse_date(date_to)
            if start and end and start > end:
                raise FeedbackError(400, "From date must be on or before the to date")
        return store.list_surveys(
            user,
            search=search,
            username=username,
            usernames=usernames,
            module=module,
            modules=modules,
            date_from=_parse_date(date_from) if date_from else None,
            date_to=_parse_date(date_to) if date_to else None,
            page=page,
            page_size=page_size,
        )

    try:
        return await asyncio.to_thread(_run)
    except FeedbackError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except Exception as exc:
        logger.exception("app survey list failed")
        raise HTTPException(status_code=503, detail="Could not read app surveys.") from exc


@router.get("/surveys/{survey_id}")
async def get_survey(survey_id: int, user: dict = Depends(require_user)):
    def _run():
        return store.get_survey(user, survey_id)

    try:
        return await asyncio.to_thread(_run)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("app survey read failed")
        raise HTTPException(status_code=503, detail="Could not read this app survey.") from exc


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    """Apply the app_feedback migration at startup, best-effort.

    Same policy as the news backend's app_users migration: log and continue. The
    table is also created on first write, so a database that is briefly
    unreachable at boot recovers on its own rather than needing a restart.
    """
    try:
        await asyncio.to_thread(store.ensure_feedback_schema)
    except Exception:
        logger.exception("app_feedback migration failed; retrying on first submission")
    try:
        await asyncio.to_thread(store.ensure_customer_schema)
    except Exception:
        logger.exception("customer feedback migration failed; retrying on first use")
    try:
        auto_status_scheduler.start()
    except Exception:
        logger.exception("feedback auto-status scheduler failed to start")
    try:
        yield
    finally:
        auto_status_scheduler.stop()


app = FastAPI(title="Feedback Backend", lifespan=lifespan)


@app.exception_handler(HTTPException)
async def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
    if isinstance(exc.detail, dict) and "error" in exc.detail:
        body = exc.detail
    else:
        body = {"error": "http_error", "detail": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content=jsonable_encoder(body))


@app.exception_handler(RequestValidationError)
async def handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder({"error": "validation_error", "detail": exc.errors()}),
    )


app.include_router(router)
app.include_router(customer_router)
