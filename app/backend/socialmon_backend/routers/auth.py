from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from socialmon_backend.dependencies import get_current_user, get_db
from socialmon_backend.models import TokenResponse, UserOut
from socialmon_backend.services.auth_service import authenticate_user, create_access_token
from socialmon_backend.services.user_service import InvalidPasswordError, change_own_password


router = APIRouter(
    prefix="/api/auth",
    tags=["Auth"],
)


class LoginRequest(BaseModel):

    email: str

    password: str


class ChangePasswordRequest(BaseModel):

    current_password: str

    new_password: str


@router.post("/login", response_model=TokenResponse)
def login(
    request: LoginRequest,
    db: Session = Depends(get_db),
):

    user = authenticate_user(db, request.email, request.password)

    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
        )

    token = create_access_token(user["id"])

    return TokenResponse(
        access_token=token,
        token_type="bearer",
        user=UserOut(**user),
    )


@router.get("/me", response_model=UserOut)
def me(
    current_user: dict = Depends(get_current_user),
):

    return UserOut(**current_user)


@router.post("/change-password")
def change_password(
    request: ChangePasswordRequest,
    current_user: dict = Depends(get_current_user),
    db: Session = Depends(get_db),
):

    try:

        change_own_password(
            db,
            current_user["id"],
            request.current_password,
            request.new_password,
        )

    except InvalidPasswordError:

        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password is incorrect",
        )

    return {
        "message": "Password changed successfully"
    }
