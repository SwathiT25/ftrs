"""Customer feedback API.

Mounted under ``/api/feedback`` next to the analyst survey. Survey routes stay
on ``POST /api/feedback`` and ``GET /api/feedback``. These paths are longer, so
they do not replace that page.

A signed-in user (the customer) can submit feedback, review their own rows,
and reply to clarifications. Manage, reports, and module create/update/archive
require the admin role, or the single account named in ``access.py``. The
stored user id always comes from ``require_user``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from auth.deps import require_user

from . import admin_store, customer_store, excel_feedback, meeting_notes_store, notifier, question_store, rtm_store
from .access import has_full_feedback_access
from .customer_store import PRIORITIES, FeedbackError

router = APIRouter(prefix="/api/feedback", tags=["customer-feedback"])
logger = logging.getLogger("backend.feedback_customer_routes")


def require_feedback_admin(user: dict = Depends(require_user)) -> dict:
    """Admin, or the one account that may open every Feedback screen.

    Scoped to Feedback. It does not grant User Management or any other admin route.
    """
    if user.get("role") == "admin" or has_full_feedback_access(user):
        return user
    raise HTTPException(
        status_code=403,
        detail={
            "error": "admin_required",
            "detail": "This action requires the admin role.",
        },
    )


class ModuleIn(BaseModel):
    name: str
    description: str = ""
    status: str = "active"


class ModuleUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None


class StatusIn(BaseModel):
    name: str
    description: str = ""
    status: str = "active"
    is_closed: bool = False
    counts_toward_aging: bool = False
    deadline_mandatory: bool = False
    resolution_remarks_required: bool = False
    applies_to_feedback: bool = True
    applies_to_rtm: bool = False
    auto_after_hours: Optional[int] = Field(None, ge=0, le=8760)
    auto_next_status_id: Optional[int] = None
    auto_developer_remarks: str = ""
    sort_order: int = Field(0, ge=0, le=9999)


class StatusUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    is_closed: Optional[bool] = None
    counts_toward_aging: Optional[bool] = None
    deadline_mandatory: Optional[bool] = None
    resolution_remarks_required: Optional[bool] = None
    applies_to_feedback: Optional[bool] = None
    applies_to_rtm: Optional[bool] = None
    auto_after_hours: Optional[int] = Field(None, ge=0, le=8760)
    auto_next_status_id: Optional[int] = None
    auto_developer_remarks: Optional[str] = None
    sort_order: Optional[int] = Field(None, ge=0, le=9999)


class ItemUpdate(BaseModel):
    developer_remarks: Optional[str] = None
    action_by_owner: Optional[str] = None
    development_status: Optional[str] = None
    meeting_date: Optional[date] = None
    meeting_clarification: Optional[str] = None
    deadline_date: Optional[date] = None


class ClarificationReply(BaseModel):
    response: str = Field(..., min_length=1)


class MeetingNotesPushIn(BaseModel):
    note_ids: list[int] = Field(..., min_length=1)
    dry_run: bool = False


class QuestionGroupIn(BaseModel):
    name: str
    description: str = ""
    sort_order: int = Field(0, ge=0, le=9999)
    status: str = "active"


class QuestionGroupUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    sort_order: Optional[int] = Field(None, ge=0, le=9999)
    status: Optional[str] = None


class QuestionIn(BaseModel):
    group_id: int
    title: str = ""
    prompt: str
    question_type: str = "choice"
    options: list = Field(default_factory=list)
    sort_order: int = Field(0, ge=0, le=9999)
    status: str = "active"


class QuestionUpdate(BaseModel):
    group_id: Optional[int] = None
    title: Optional[str] = None
    prompt: Optional[str] = None
    question_type: Optional[str] = None
    options: Optional[list] = None
    sort_order: Optional[int] = Field(None, ge=0, le=9999)
    status: Optional[str] = None


class EmailSettingsIn(BaseModel):
    enabled: bool = True
    smtp_host: str
    smtp_port: int = Field(587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: str = Field("", max_length=512)
    from_email: str = ""
    use_tls: bool = True


class EmailRouteIn(BaseModel):
    lead_name: str = Field("", max_length=200)
    to_emails: list[str] = Field(default_factory=list)
    cc_emails: list[str] = Field(default_factory=list)
    notify_on_new: bool = True
    notify_on_status: bool = True
    enabled: bool = True


def _call(fn):
    try:
        return fn()
    except FeedbackError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _admin_call(fn):
    try:
        return _call(fn)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/priorities")
def list_priorities(_user: dict = Depends(require_user)) -> dict:
    statuses = _call(customer_store.list_statuses)
    return {
        "priorities": [{"name": name} for name in PRIORITIES],
        "development_statuses": [row["name"] for row in statuses],
        "statuses": statuses,
    }


@router.get("/roster")
def list_roster(_user: dict = Depends(require_user)) -> list[dict]:
    return _call(customer_store.list_roster)


@router.get("/modules")
def list_modules(
    status: Optional[str] = None,
    _user: dict = Depends(require_user),
) -> list[dict]:
    include_archived = (status or "").strip().lower() == "all"
    return _call(lambda: customer_store.list_modules(include_archived=include_archived))


@router.post("/modules", status_code=201)
def create_module(payload: ModuleIn, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: customer_store.create_module(user, payload.name, payload.description, payload.status))


@router.put("/modules/{module_id}")
def update_module(module_id: int, payload: ModuleUpdate, _user: dict = Depends(require_feedback_admin)) -> dict:
    data = payload.model_dump(exclude_unset=True)
    return _call(lambda: customer_store.update_module(
        _user,
        module_id,
        data.get("name") if "name" in data else None,
        data.get("description") if "description" in data else None,
        data.get("status") if "status" in data else None,
    ))


@router.delete("/modules/{module_id}")
def archive_module(module_id: int, _user: dict = Depends(require_feedback_admin)) -> dict:
    _call(lambda: customer_store.archive_module(_user, module_id))
    return {"message": "Module archived"}


@router.get("/statuses")
def list_statuses(
    status: Optional[str] = None,
    _user: dict = Depends(require_user),
) -> list[dict]:
    return _call(lambda: customer_store.list_statuses(status=status))


@router.post("/statuses", status_code=201)
def create_status(payload: StatusIn, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: customer_store.create_status(
        user,
        payload.name,
        payload.description,
        payload.status,
        is_closed=payload.is_closed,
        counts_toward_aging=payload.counts_toward_aging,
        deadline_mandatory=payload.deadline_mandatory,
        resolution_remarks_required=payload.resolution_remarks_required,
        applies_to_feedback=payload.applies_to_feedback,
        applies_to_rtm=payload.applies_to_rtm,
        auto_after_hours=payload.auto_after_hours,
        auto_next_status_id=payload.auto_next_status_id,
        auto_developer_remarks=payload.auto_developer_remarks,
        sort_order=payload.sort_order,
    ))


@router.put("/statuses/{status_id}")
def update_status(status_id: int, payload: StatusUpdate, _user: dict = Depends(require_feedback_admin)) -> dict:
    data = payload.model_dump(exclude_unset=True)
    update_auto = any(
        key in data
        for key in ("auto_after_hours", "auto_next_status_id", "auto_developer_remarks")
    )
    return _call(lambda: customer_store.update_status(
        _user,
        status_id,
        data.get("name") if "name" in data else None,
        data.get("description") if "description" in data else None,
        data.get("status") if "status" in data else None,
        is_closed=data.get("is_closed") if "is_closed" in data else None,
        counts_toward_aging=data.get("counts_toward_aging") if "counts_toward_aging" in data else None,
        deadline_mandatory=data.get("deadline_mandatory") if "deadline_mandatory" in data else None,
        resolution_remarks_required=(
            data.get("resolution_remarks_required") if "resolution_remarks_required" in data else None
        ),
        applies_to_feedback=data.get("applies_to_feedback") if "applies_to_feedback" in data else None,
        applies_to_rtm=data.get("applies_to_rtm") if "applies_to_rtm" in data else None,
        auto_after_hours=data.get("auto_after_hours") if update_auto else None,
        auto_next_status_id=data.get("auto_next_status_id") if update_auto else None,
        auto_developer_remarks=data.get("auto_developer_remarks", "") if update_auto else None,
        update_auto=update_auto,
        sort_order=data.get("sort_order") if "sort_order" in data else None,
    ))


@router.delete("/statuses/{status_id}")
def archive_status(status_id: int, _user: dict = Depends(require_feedback_admin)) -> dict:
    _call(lambda: customer_store.archive_status(_user, status_id))
    return {"message": "Status archived"}


@router.get("/question-groups")
def list_question_groups(
    status: Optional[str] = None,
    user: dict = Depends(require_user),
) -> list[dict]:
    include_archived = (
        user.get("role") == "admin" or has_full_feedback_access(user)
    ) and (status or "").strip().lower() == "all"
    return _call(lambda: question_store.list_groups(include_archived=include_archived))


@router.post("/question-groups", status_code=201)
def create_question_group(payload: QuestionGroupIn, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: question_store.create_group(
        user, payload.name, payload.description, payload.sort_order, payload.status,
    ))


@router.put("/question-groups/{group_id}")
def update_question_group(
    group_id: int,
    payload: QuestionGroupUpdate,
    user: dict = Depends(require_feedback_admin),
) -> dict:
    data = payload.model_dump(exclude_unset=True)
    return _call(lambda: question_store.update_group(
        user,
        group_id,
        data.get("name") if "name" in data else None,
        data.get("description") if "description" in data else None,
        data.get("sort_order") if "sort_order" in data else None,
        data.get("status") if "status" in data else None,
    ))


@router.delete("/question-groups/{group_id}")
def archive_question_group(group_id: int, user: dict = Depends(require_feedback_admin)) -> dict:
    _call(lambda: question_store.archive_group(user, group_id))
    return {"message": "Subgroup archived"}


@router.post("/questions", status_code=201)
def create_question(payload: QuestionIn, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: question_store.create_question(
        user,
        payload.group_id,
        payload.prompt,
        payload.question_type,
        payload.options,
        payload.sort_order,
        payload.status,
        title=payload.title,
    ))


@router.put("/questions/{question_id}")
def update_question(
    question_id: int,
    payload: QuestionUpdate,
    user: dict = Depends(require_feedback_admin),
) -> dict:
    data = payload.model_dump(exclude_unset=True)
    return _call(lambda: question_store.update_question(
        user,
        question_id,
        data.get("group_id") if "group_id" in data else None,
        data.get("prompt") if "prompt" in data else None,
        data.get("question_type") if "question_type" in data else None,
        data.get("options") if "options" in data else None,
        data.get("sort_order") if "sort_order" in data else None,
        data.get("status") if "status" in data else None,
        title=data.get("title") if "title" in data else None,
    ))


@router.delete("/questions/{question_id}")
def archive_question(question_id: int, user: dict = Depends(require_feedback_admin)) -> dict:
    _call(lambda: question_store.archive_question(user, question_id))
    return {"message": "Question archived"}


@router.get("/batches/excel-template")
def download_excel_template(
    given_by: Optional[str] = None,
    _user: dict = Depends(require_user),
):
    def _build():
        modules = customer_store.list_modules(include_archived=False)
        roster = customer_store.list_roster()
        roster_names = [row.get("name") for row in roster if row.get("name")]
        content, filename = excel_feedback.build_template(
            modules,
            roster_names=roster_names,
            default_given_by=(given_by or "").strip() or None,
        )
        return content, filename

    content, filename = _call(_build)
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/batches/excel-preview")
async def preview_excel_import(
    file: UploadFile = File(...),
    _user: dict = Depends(require_user),
):
    name = (file.filename or "").lower()
    if not name.endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Upload an .xlsx Excel file")
    content = await file.read()

    def _preview():
        modules = customer_store.list_modules(include_archived=False)
        return excel_feedback.preview_workbook(content, modules)

    return await asyncio.to_thread(_call, _preview)


def _list_kwargs(
    *,
    view: Optional[str],
    module_id: Optional[int],
    module_ids: Optional[list[int]],
    priority: Optional[str],
    priorities: Optional[list[str]],
    source: Optional[str],
    search: Optional[str],
    development_status: Optional[str],
    development_statuses: Optional[list[str]],
    date_from: Optional[str],
    date_to: Optional[str],
    deadline_from: Optional[str],
    deadline_to: Optional[str],
    given_by: Optional[str],
    given_by_values: Optional[list[str]],
    item_ids: Optional[str] = None,
    sort: Optional[str],
    order: Optional[str],
    page: Optional[int] = None,
    page_size: Optional[int] = None,
) -> dict:
    return {
        "view": view or "",
        "module_id": module_id,
        "module_ids": module_ids,
        "priority": priority,
        "priorities": priorities,
        "source": source,
        "search": search,
        "development_status": development_status,
        "development_statuses": development_statuses,
        "date_from": customer_store._parse_date(date_from) if date_from else None,
        "date_to": customer_store._parse_date(date_to) if date_to else None,
        "deadline_from": customer_store._parse_date(deadline_from) if deadline_from else None,
        "deadline_to": customer_store._parse_date(deadline_to) if deadline_to else None,
        "given_by": given_by,
        "given_by_values": given_by_values,
        "item_ids": item_ids,
        "sort": sort,
        "order": order,
        "page": page,
        "page_size": page_size,
    }


@router.get("/batches")
def list_batches(
    module_id: Optional[int] = None,
    module_ids: Optional[list[int]] = Query(None),
    priority: Optional[str] = None,
    priorities: Optional[list[str]] = Query(None),
    source: Optional[str] = None,
    search: Optional[str] = None,
    development_status: Optional[str] = None,
    development_statuses: Optional[list[str]] = Query(None),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    deadline_from: Optional[str] = None,
    deadline_to: Optional[str] = None,
    given_by: Optional[str] = None,
    given_by_values: Optional[list[str]] = Query(None),
    item_ids: Optional[str] = None,
    sort: Optional[str] = None,
    order: Optional[str] = None,
    view: Optional[str] = None,
    page: Optional[int] = None,
    page_size: Optional[int] = None,
    user: dict = Depends(require_user),
):
    """List feedback items. Pass ``page`` / ``page_size`` for a paginated payload.

    ``date_from`` / ``date_to`` filter on the entry date (when the row was
    submitted). ``deadline_from`` / ``deadline_to`` filter on deadline date.
    ``item_ids`` is a comma-separated list; when set it takes precedence over
    the other filters. ``sort`` is ``id``, ``serial_no``, ``module``, ``date``,
    ``deadline``, or ``priority``.
    """
    def _run():
        return customer_store.list_items(user, **_list_kwargs(
            view=view,
            module_id=module_id,
            module_ids=module_ids,
            priority=priority,
            priorities=priorities,
            source=source,
            search=search,
            development_status=development_status,
            development_statuses=development_statuses,
            date_from=date_from,
            date_to=date_to,
            deadline_from=deadline_from,
            deadline_to=deadline_to,
            given_by=given_by,
            given_by_values=given_by_values,
            item_ids=item_ids,
            sort=sort,
            order=order,
            page=page,
            page_size=page_size,
        ))

    return _call(_run)


@router.get("/batches/export")
def export_batches(
    module_id: Optional[int] = None,
    module_ids: Optional[list[int]] = Query(None),
    priority: Optional[str] = None,
    priorities: Optional[list[str]] = Query(None),
    source: Optional[str] = None,
    search: Optional[str] = None,
    development_status: Optional[str] = None,
    development_statuses: Optional[list[str]] = Query(None),
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    deadline_from: Optional[str] = None,
    deadline_to: Optional[str] = None,
    given_by: Optional[str] = None,
    given_by_values: Optional[list[str]] = Query(None),
    item_ids: Optional[str] = None,
    sort: Optional[str] = None,
    order: Optional[str] = None,
    user: dict = Depends(require_feedback_admin),
):
    """Excel of the filtered manage-feedback rows, not just the current page.

    ``item_ids`` (comma-separated) exports those rows and ignores other filters.
    """
    def _build():
        items = customer_store.list_items(
            user,
            **_list_kwargs(
                view="vendor",
                module_id=module_id,
                module_ids=module_ids,
                priority=priority,
                priorities=priorities,
                source=source,
                search=search,
                development_status=development_status,
                development_statuses=development_statuses,
                date_from=date_from,
                date_to=date_to,
                deadline_from=deadline_from,
                deadline_to=deadline_to,
                given_by=given_by,
                given_by_values=given_by_values,
                item_ids=item_ids,
                sort=sort,
                order=order,
            ),
        )
        customer_store.attach_export_images(items)
        return excel_feedback.build_observations_workbook(items)

    content, filename = _call(_build)
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/batches", status_code=201)
async def create_feedback_batch(request: Request, user: dict = Depends(require_user)):
    form = await request.form()
    items_raw = form.get("items")
    if not items_raw:
        raise HTTPException(status_code=400, detail="items is required")
    try:
        parsed = json.loads(items_raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="items must be JSON") from exc
    if not isinstance(parsed, list) or not parsed:
        raise HTTPException(status_code=400, detail="Add at least one feedback item")
    specs = []
    for index, raw in enumerate(parsed):
        if not isinstance(raw, dict):
            raise HTTPException(status_code=400, detail="Each item must be an object")
        uploads = []
        for upload in form.getlist(f"images_{index}"):
            if not getattr(upload, "filename", None):
                continue
            uploads.append({
                "filename": upload.filename,
                "content_type": upload.content_type,
                "content": await upload.read(),
            })
        specs.append({**raw, "uploads": uploads})
    result = await asyncio.to_thread(_call, lambda: customer_store.create_batch(user, specs))
    notification_items = result.pop("_notification_items", [])
    results = await asyncio.gather(*[
        asyncio.to_thread(
            notifier.send_customer_feedback_email,
            item,
            "survey_received" if item.get("kind") == "app_survey" else "feedback_received",
            user.get("id"),
        )
        for item in notification_items
    ], return_exceptions=True)
    for failure in (result for result in results if isinstance(result, Exception)):
        logger.warning("feedback email trigger failed after submission was saved: %r", failure)
    return result


@router.get("/batches/{batch_id}")
def get_batch(batch_id: int, user: dict = Depends(require_user)) -> dict:
    return _call(lambda: customer_store.get_batch(user, batch_id))


@router.put("/batches/{batch_id}/items/{item_id}")
async def update_item(
    batch_id: int,
    item_id: int,
    payload: ItemUpdate,
    user: dict = Depends(require_feedback_admin),
) -> dict:
    result = await asyncio.to_thread(
        _call,
        lambda: customer_store.update_item(user, batch_id, item_id, payload.model_dump(exclude_unset=True)),
    )
    notification = result.pop("_status_notification", None)
    if notification:
        try:
            await asyncio.to_thread(
                notifier.send_customer_feedback_email,
                notification,
                "status_changed",
                user.get("id"),
            )
        except Exception:
            logger.exception("feedback status email failed after status was saved")
    return result


@router.put("/batches/{batch_id}/items/{item_id}/entry")
async def update_entry(
    batch_id: int,
    item_id: int,
    request: Request,
    user: dict = Depends(require_feedback_admin),
) -> dict:
    """Update the Feedback Form fields (module, description, survey, images) for one row."""
    form = await request.form()
    answers_raw = form.get("answers") or "[]"
    try:
        answers = json.loads(answers_raw)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="answers must be JSON") from exc
    uploads = []
    for upload in form.getlist("images"):
        if not getattr(upload, "filename", None):
            continue
        uploads.append({
            "filename": upload.filename,
            "content_type": upload.content_type,
            "content": await upload.read(),
        })
    spec = {
        "module_id": form.get("module_id"),
        "description": form.get("description") or "",
        "priority": form.get("priority"),
        "feedback_date": form.get("feedback_date"),
        "answers": answers,
        "uploads": uploads,
    }
    return await asyncio.to_thread(
        _call,
        lambda: customer_store.update_entry(user, batch_id, item_id, spec),
    )


@router.get("/items/status-history")
def item_status_history(item_ids: str = "", user: dict = Depends(require_user)) -> dict:
    """Saved status and resolution remarks for the given feedback items.

    Newest first. A customer only receives items they submitted.
    """
    return _call(lambda: customer_store.status_history(user, item_ids))


@router.delete("/batches/{batch_id}/items/{item_id}")
def delete_item(batch_id: int, item_id: int, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: customer_store.delete_item(user, batch_id, item_id))


@router.post("/items/{item_id}/restore")
def restore_item(item_id: int, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: customer_store.restore_item(user, item_id))


@router.get("/admin/email-management")
def get_email_management(_user: dict = Depends(require_feedback_admin)) -> dict:
    return _admin_call(admin_store.get_email_management)


@router.put("/admin/email-settings")
def save_email_settings(payload: EmailSettingsIn, user: dict = Depends(require_feedback_admin)) -> dict:
    return _admin_call(lambda: admin_store.save_email_settings(user, payload.model_dump()))


@router.put("/admin/email-routes/{module_id}")
def save_email_route(module_id: int, payload: EmailRouteIn, user: dict = Depends(require_feedback_admin)) -> dict:
    return _admin_call(lambda: admin_store.save_email_route(user, module_id, payload.model_dump()))


@router.delete("/admin/email-routes/{module_id}")
def delete_email_route(module_id: int, user: dict = Depends(require_feedback_admin)) -> dict:
    _admin_call(lambda: admin_store.delete_email_route(user, module_id))
    return {"message": "Module email route deleted"}


@router.get("/admin/audit-logs")
def list_feedback_audit_logs(
    action: str = "",
    module_id: Optional[int] = None,
    search: str = "",
    item_ids: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 1,
    page_size: int = 25,
    _user: dict = Depends(require_feedback_admin),
) -> dict:
    """``item_ids`` is one or more observation IDs (serial_no), comma-separated."""
    return _admin_call(lambda: admin_store.list_audit_logs(
        action=action,
        module_id=module_id,
        search=search.strip(),
        item_ids=item_ids,
        date_from=customer_store._parse_date(date_from) if date_from else None,
        date_to=customer_store._parse_date(date_to) if date_to else None,
        page=page,
        page_size=page_size,
    ))


@router.get("/admin/email-logs")
def list_feedback_email_logs(
    status: str = "",
    trigger_type: str = "",
    module_id: Optional[int] = None,
    search: str = "",
    item_ids: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    page: int = 1,
    page_size: int = 25,
    _user: dict = Depends(require_feedback_admin),
) -> dict:
    return _admin_call(lambda: admin_store.list_email_logs(
        status=status,
        trigger_type=trigger_type,
        module_id=module_id,
        search=search.strip(),
        item_ids=item_ids,
        date_from=customer_store._parse_date(date_from) if date_from else None,
        date_to=customer_store._parse_date(date_to) if date_to else None,
        page=page,
        page_size=page_size,
    ))


@router.post("/batches/{batch_id}/items/{item_id}/reply-clarification")
def reply_item_clarification(
    batch_id: int,
    item_id: int,
    payload: ClarificationReply,
    user: dict = Depends(require_user),
) -> dict:
    return _call(lambda: customer_store.reply_clarification(user, batch_id, item_id, payload.response))


@router.get("/reports/summary")
def feedback_report_summary(
    module_id: Optional[int] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    deadline_from: Optional[str] = None,
    deadline_to: Optional[str] = None,
    user: dict = Depends(require_feedback_admin),
) -> dict:
    return _call(lambda: customer_store.report_summary(
        user,
        module_id,
        date_from=customer_store._parse_date(date_from) if date_from else None,
        date_to=customer_store._parse_date(date_to) if date_to else None,
        deadline_from=customer_store._parse_date(deadline_from) if deadline_from else None,
        deadline_to=customer_store._parse_date(deadline_to) if deadline_to else None,
    ))


@router.get("/items/{item_id}/images/{slot}")
def download_feedback_image(item_id: int, slot: int, user: dict = Depends(require_user)):
    path, filename, content_type = _call(lambda: customer_store.image_file(user, item_id, slot))
    # content_type is the sniffed raster type or None (legacy/unknown bytes: forced download, opaque type).
    headers = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"}
    if content_type:
        return FileResponse(path, filename=filename or "image", media_type=content_type, headers=headers, content_disposition_type="inline")
    return FileResponse(path, filename=filename or "attachment", media_type="application/octet-stream", headers=headers)


# ── Meeting Notes ────────────────────────────────────────────────────────────


@router.get("/meeting-names")
def list_meeting_names(user: dict = Depends(require_feedback_admin)) -> list[dict]:
    """Master list of meeting names used by Meeting Notes."""
    return _call(lambda: meeting_notes_store.list_meeting_names(user))


@router.get("/meeting-notes")
def list_meeting_notes(
    status: Optional[str] = Query("pending"),
    search: Optional[str] = None,
    meeting_name_id: Optional[int] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    user: dict = Depends(require_feedback_admin),
) -> dict:
    """List meeting notes. ``status`` is pending | pushed | all."""
    return _call(lambda: meeting_notes_store.list_notes(
        user,
        status=status,
        page=page,
        page_size=page_size,
        search=search,
        meeting_name_id=meeting_name_id,
    ))


@router.post("/meeting-notes", status_code=201)
async def create_meeting_note(request: Request, user: dict = Depends(require_feedback_admin)):
    """Create a meeting note. Only description is required."""
    form = await request.form()
    uploads = []
    for upload in form.getlist("images"):
        if not getattr(upload, "filename", None):
            continue
        uploads.append({
            "filename": upload.filename,
            "content_type": upload.content_type,
            "content": await upload.read(),
        })
    module_raw = form.get("module_id")
    module_id = None
    if module_raw not in (None, ""):
        try:
            module_id = int(module_raw)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid module") from exc
    spec = {
        "note_date": form.get("note_date") or form.get("date") or None,
        "description": form.get("description") or "",
        "given_by": form.get("given_by") or form.get("raised_by") or "",
        "deadline_date": form.get("deadline_date") or form.get("deadline") or None,
        "action_by_owner": form.get("action_by_owner") or form.get("owner") or "",
        "module_id": module_id,
        "meeting_name": form.get("meeting_name") or form.get("meeting") or "",
    }
    return await asyncio.to_thread(
        _call, lambda: meeting_notes_store.create_note(user, spec, uploads),
    )


@router.post("/meeting-notes/push")
def push_meeting_notes(
    payload: MeetingNotesPushIn,
    user: dict = Depends(require_feedback_admin),
) -> dict:
    """Push selected pending notes into feedback (shared serial continuum).

    Pass ``dry_run: true`` to validate and preview the next serials without
    inserting into ``feedback_items`` or marking notes as pushed.
    """
    return _call(lambda: meeting_notes_store.push_to_feedback(
        user, payload.note_ids, dry_run=payload.dry_run,
    ))


@router.get("/meeting-notes/{note_id}")
def get_meeting_note(note_id: int, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: meeting_notes_store.get_note(user, note_id))


@router.put("/meeting-notes/{note_id}")
async def update_meeting_note(
    note_id: int,
    request: Request,
    user: dict = Depends(require_feedback_admin),
):
    """Update a pending meeting note (grid edits). Pushed notes are read-only."""
    form = await request.form()
    uploads = []
    for upload in form.getlist("images"):
        if not getattr(upload, "filename", None):
            continue
        uploads.append({
            "filename": upload.filename,
            "content_type": upload.content_type,
            "content": await upload.read(),
        })
    spec: dict = {}
    for key in (
        "description", "note_date", "date", "deadline_date", "deadline",
        "given_by", "raised_by", "action_by_owner", "owner", "module_id",
        "meeting_name", "meeting",
    ):
        if key in form:
            spec[key] = form.get(key)
    if "module_id" in spec and spec["module_id"] in (None, ""):
        spec["module_id"] = None
    elif "module_id" in spec:
        try:
            spec["module_id"] = int(spec["module_id"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Invalid module") from exc
    return await asyncio.to_thread(
        _call, lambda: meeting_notes_store.update_note(user, note_id, spec, uploads),
    )


@router.get("/meeting-notes/{note_id}/images/{image_id}")
def download_meeting_note_image(
    note_id: int,
    image_id: int,
    user: dict = Depends(require_feedback_admin),
):
    payload = _call(lambda: meeting_notes_store.get_note_image(user, note_id, image_id))
    headers = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"}
    return Response(
        content=payload["content"],
        media_type=payload["content_type"],
        headers={
            **headers,
            "Content-Disposition": f'inline; filename="{payload["filename"]}"',
        },
    )


class RtmIn(BaseModel):
    rtm_no: int = Field(..., ge=1, le=1_000_000)
    rsqr_ref: str = ""
    feature: str = ""
    category: str = ""
    requirement_text: str = ""
    delivery_notes: str = ""
    phase_id: Optional[int] = None
    development_status: str = "Open"
    status_started_on: Optional[date] = None
    deadline_date: Optional[date] = None
    developer_remarks: str = ""
    general_remarks: str = ""
    test_cases: str = ""


class PhaseIn(BaseModel):
    code: str
    name: str = ""
    description: str = ""
    status: str = "active"
    sort_order: int = Field(0, ge=0, le=9999)


class PhaseUpdate(BaseModel):
    code: Optional[str] = None
    name: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    sort_order: Optional[int] = Field(None, ge=0, le=9999)


@router.get("/rtm/phases")
def list_rtm_phases(
    status: Optional[str] = None,
    _user: dict = Depends(require_feedback_admin),
) -> list[dict]:
    return _call(lambda: rtm_store.list_phases(status=status))


@router.post("/rtm/phases", status_code=201)
def create_rtm_phase(payload: PhaseIn, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: rtm_store.create_phase(
        user, payload.code, payload.name, payload.description, payload.status, payload.sort_order,
    ))


@router.put("/rtm/phases/{phase_id}")
def update_rtm_phase(phase_id: int, payload: PhaseUpdate, user: dict = Depends(require_feedback_admin)) -> dict:
    data = payload.model_dump(exclude_unset=True)
    return _call(lambda: rtm_store.update_phase(user, phase_id, data))


@router.delete("/rtm/phases/{phase_id}")
def archive_rtm_phase(phase_id: int, user: dict = Depends(require_feedback_admin)) -> dict:
    _call(lambda: rtm_store.archive_phase(user, phase_id))
    return {"message": "Phase archived"}


@router.get("/rtm/export")
def export_rtm_items(
    search: str = "",
    category: list[str] = Query(default=[]),
    phase: list[str] = Query(default=[]),
    status: list[str] = Query(default=[]),
    deadline_from: Optional[date] = None,
    deadline_to: Optional[date] = None,
    sort: str = "rtm_no",
    order: str = "asc",
    _user: dict = Depends(require_feedback_admin),
):
    """Excel of every RTM row matching the grid filters, not only the current page."""
    def _build():
        data = rtm_store.list_items(
            search=search,
            categories=category,
            phases=phase,
            statuses=status,
            deadline_from=deadline_from,
            deadline_to=deadline_to,
            sort=sort,
            order=order,
            unpaged=True,
        )
        return rtm_store.build_workbook(data["items"])

    content, filename = _call(_build)
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/rtm/items")
def list_rtm_items(
    search: str = "",
    category: list[str] = Query(default=[]),
    phase: list[str] = Query(default=[]),
    status: list[str] = Query(default=[]),
    deadline_from: Optional[date] = None,
    deadline_to: Optional[date] = None,
    sort: str = "rtm_no",
    order: str = "asc",
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=100),
    _user: dict = Depends(require_feedback_admin),
) -> dict:
    return _call(lambda: rtm_store.list_items(
        search=search,
        categories=category,
        phases=phase,
        statuses=status,
        deadline_from=deadline_from,
        deadline_to=deadline_to,
        sort=sort,
        order=order,
        page=page,
        page_size=page_size,
    ))


@router.post("/rtm/items", status_code=201)
def create_rtm_item(payload: RtmIn, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: rtm_store.create_item(user, payload.model_dump()))


@router.put("/rtm/items/{item_id}")
def update_rtm_item(item_id: int, payload: RtmIn, user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: rtm_store.update_item(user, item_id, payload.model_dump()))


@router.get("/rtm/items/{item_id}/history")
def rtm_item_history(item_id: int, _user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(lambda: rtm_store.item_history(item_id))


@router.get("/rtm/report")
def rtm_report(_user: dict = Depends(require_feedback_admin)) -> dict:
    return _call(rtm_store.report)

