"""Authentication and user session routes."""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Body, Header, HTTPException, status
from pydantic import BaseModel, Field

from chat_store import chat_store

logger = logging.getLogger(__name__)

router = APIRouter()


class SignUpRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=50, description="Unique username")
    full_name: str = Field(..., min_length=1, max_length=100, description="Full display name")
    password: str = Field(..., min_length=4, description="User password")
    email: Optional[str] = Field(default=None, description="Optional corporate email")
    roles: Optional[list[str]] = Field(default=None, description="Optional initial roles")


class LoginRequest(BaseModel):
    username: str = Field(..., description="Username or email")
    password: str = Field(..., description="Password")


@router.post("/signup", status_code=status.HTTP_201_CREATED)
async def user_signup(req: SignUpRequest) -> dict[str, Any]:
    """Registers a new user account with initial role assignment."""
    try:
        user = chat_store.create_user(
            username=req.username,
            full_name=req.full_name,
            password=req.password,
            email=req.email,
            roles=req.roles,
        )
        return {"status": "created", "user": user}
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e),
        )
    except Exception as e:
        logger.error("Signup error: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to register user account.",
        )


@router.post("/login")
async def user_login(req: LoginRequest) -> dict[str, Any]:
    """Authenticates credentials and returns user profile with assigned roles."""
    user = chat_store.authenticate_user(req.username, req.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password.",
        )
    return {"status": "authenticated", "user": user}


@router.get("/me")
async def get_current_user_profile(
    x_user_id: Optional[str] = Header(None, alias="X-User-ID"),
) -> dict[str, Any]:
    """Fetches user profile by user ID header."""
    if not x_user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing authentication credentials.",
        )
    user = chat_store.get_user(x_user_id)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found.",
        )
    return {"user": user}
