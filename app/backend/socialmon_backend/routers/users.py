from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from socialmon_backend.dependencies import get_db, require_admin
from socialmon_backend.models import UserOut
from socialmon_backend.services.user_service import (
    EmailAlreadyExistsError,
    LastAdminError,
    UserNotFoundError,
    create_user,
    list_users,
    reset_password,
    update_user,
)


router = APIRouter(
    prefix="/api/users",
    tags=["Users"],
    dependencies=[Depends(require_admin)],
)


class CreateUserRequest(BaseModel):

    email: str

    name: str

    password: str

    role: str = "user"


class UpdateUserRequest(BaseModel):

    name: Optional[str] = None

    role: Optional[str] = None

    is_active: Optional[bool] = None


class ResetPasswordRequest(BaseModel):

    new_password: str


@router.get("", response_model=list[UserOut])
def get_users(
    db: Session = Depends(get_db),
):

    return list_users(db)


@router.post("", response_model=UserOut)
def create_user_endpoint(
    request: CreateUserRequest,
    db: Session = Depends(get_db),
):

    try:

        return create_user(
            db,
            request.email,
            request.name,
            request.password,
            request.role,
        )

    except EmailAlreadyExistsError:

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"A user with email {request.email} already exists",
        )


@router.patch("/{user_id}", response_model=UserOut)
def update_user_endpoint(
    user_id: int,
    request: UpdateUserRequest,
    db: Session = Depends(get_db),
):

    try:

        return update_user(
            db,
            user_id,
            name=request.name,
            role=request.role,
            is_active=request.is_active,
        )

    except UserNotFoundError:

        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    except LastAdminError:

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot remove the last active admin",
        )


@router.post("/{user_id}/reset-password")
def reset_password_endpoint(
    user_id: int,
    request: ResetPasswordRequest,
    db: Session = Depends(get_db),
):

    try:

        reset_password(db, user_id, request.new_password)

    except UserNotFoundError:

        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    return {
        "message": "Password reset successfully"
    }
