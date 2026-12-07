"""Authentication, RBAC claims, and WebSocket ticket API routes."""
from __future__ import annotations

from typing import Any, Dict
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from ...security import (
    get_current_user,
    require_roles,
    create_ws_ticket,
    set_user_role,
    VALID_ROLES,
)

router = APIRouter(prefix="", tags=["auth"])


class WsTicketResponse(BaseModel):
    ticket: str
    expires_in_seconds: int = 60
    user_id: str
    role: str


@router.post("/ws/ticket", response_model=WsTicketResponse)
async def generate_ws_ticket(
    user: dict[str, Any] = Depends(require_roles("viewer", "evaluator", "operator", "admin")),
) -> dict:
    """Generate a single-use, 60-second connection ticket for WebSocket /ws/state."""
    ticket = create_ws_ticket(user, ttl_seconds=60.0)
    return {
        "ticket": ticket,
        "expires_in_seconds": 60,
        "user_id": user["uid"],
        "role": user["role"],
    }


class SetClaimsRequest(BaseModel):
    uid: str
    role: str = Field(..., description="Role to assign: customer, viewer, evaluator, operator, or admin")


@router.post("/auth/claims")
async def assign_user_role(
    req: SetClaimsRequest,
    admin_user: dict[str, Any] = Depends(require_roles("admin")),
) -> dict:
    """Assign custom claims role to a user. Restricted strictly to administrators."""
    if req.role.lower() not in VALID_ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Role must be one of: {sorted(list(VALID_ROLES))}",
        )
    try:
        set_user_role(req.uid, req.role.lower())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except Exception as exc:
        err_str = str(exc).lower()
        if "user" in err_str and ("not found" in err_str or "does not exist" in err_str):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Firebase user '{req.uid}' not found.",
            )
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc))

    return {
        "status": "ok",
        "uid": req.uid,
        "role": req.role.lower(),
        "assigned_by": admin_user["uid"],
    }


@router.get("/auth/me")
async def get_my_profile(
    user: dict[str, Any] = Depends(get_current_user),
) -> dict:
    """Return the verified identity and permissions of the caller."""
    return {
        "uid": user["uid"],
        "email": user.get("email"),
        "role": user["role"],
        "claims": user.get("claims", {}),
    }
