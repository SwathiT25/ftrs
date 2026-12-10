from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from socialmon_backend.dependencies import get_db, require_admin
from socialmon_backend.models import AlertEmailOut
from socialmon_backend.services.alert_email_service import (
    AlertEmailNotFoundError,
    EmailAlreadyExistsError,
    create_alert_email,
    delete_alert_email,
    list_alert_emails,
    update_alert_email,
)


router = APIRouter(
    prefix="/api/alert-emails",
    tags=["Alert Emails"],
    dependencies=[Depends(require_admin)],
)


class CreateAlertEmailRequest(BaseModel):

    email: str

    label: Optional[str] = None


class UpdateAlertEmailRequest(BaseModel):

    label: Optional[str] = None

    is_active: Optional[bool] = None


@router.get("", response_model=list[AlertEmailOut])
def get_alert_emails(
    db: Session = Depends(get_db),
):

    return list_alert_emails(db)


@router.post("", response_model=AlertEmailOut)
def create_alert_email_endpoint(
    request: CreateAlertEmailRequest,
    db: Session = Depends(get_db),
):

    try:

        return create_alert_email(db, request.email, request.label)

    except EmailAlreadyExistsError:

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"{request.email} is already in the alert list",
        )


@router.patch("/{alert_email_id}", response_model=AlertEmailOut)
def update_alert_email_endpoint(
    alert_email_id: int,
    request: UpdateAlertEmailRequest,
    db: Session = Depends(get_db),
):

    try:

        return update_alert_email(
            db,
            alert_email_id,
            label=request.label,
            is_active=request.is_active,
        )

    except AlertEmailNotFoundError:

        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Alert email not found",
        )


@router.delete("/{alert_email_id}")
def delete_alert_email_endpoint(
    alert_email_id: int,
    db: Session = Depends(get_db),
):

    try:

        delete_alert_email(db, alert_email_id)

    except AlertEmailNotFoundError:

        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Alert email not found",
        )

    return {
        "message": "Alert email removed"
    }
