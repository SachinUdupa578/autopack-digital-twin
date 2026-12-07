"""Security: Firebase ID-token verification, role-based access, and WebSocket tickets.

Defects corrected:
- get_optional_current_user: an invalid/expired token now returns HTTP 401 (not None).
  None is ONLY returned when NO credential is supplied at all.
- set_user_role: now merges claims rather than replacing the whole claims object,
  so unrelated existing custom claims are preserved.
- VALID_ROLES includes 'viewer' consistently.
- WebSocket evaluator access is correctly permitted.
- Authentication infrastructure failures raise HTTP 503, not silently degrading to anonymous.
"""
from __future__ import annotations

import logging
import secrets
import time
from typing import Any, Optional

from fastapi import Depends, HTTPException, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from firebase_admin import auth, get_app
from firebase_admin.exceptions import FirebaseError

from .config.settings import get_settings

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False)

VALID_ROLES = {"customer", "viewer", "evaluator", "operator", "admin"}

# In-memory single-use ticket store for authenticated WebSockets
# ticket -> (expiry_timestamp, user_dict)
_WS_TICKETS: dict[str, tuple[float, dict[str, Any]]] = {}


def create_ws_ticket(user: dict[str, Any], ttl_seconds: float = 60.0) -> str:
    """Generate a secure, short-lived, single-use ticket for WebSocket connection."""
    now = time.time()
    # Clean up expired tickets
    expired = [k for k, (exp, _) in list(_WS_TICKETS.items()) if exp < now]
    for k in expired:
        _WS_TICKETS.pop(k, None)

    ticket = f"wstk_{secrets.token_urlsafe(32)}"
    _WS_TICKETS[ticket] = (now + ttl_seconds, user)
    return ticket


def validate_and_consume_ws_ticket(ticket: str) -> Optional[dict[str, Any]]:
    """Validate and immediately consume a single-use WebSocket ticket."""
    if not ticket or not isinstance(ticket, str):
        return None

    entry = _WS_TICKETS.pop(ticket, None)
    if entry is None:
        return None

    expiry, user = entry
    if time.time() > expiry:
        return None

    return user


def set_user_role(uid: str, role: str) -> None:
    """Assign a role claim to a Firebase user, preserving all other existing claims.

    Uses get() + merge so an ordinary role change does NOT erase unrelated claims.
    """
    role = role.lower()
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{role}'. Must be one of {VALID_ROLES}")

    from .db.firestore_client import get_firestore_client
    get_firestore_client()  # Ensure Firebase is initialized
    app = get_app("autopack")

    try:
        # Fetch existing custom claims and merge
        user_record = auth.get_user(uid, app=app)
        existing_claims: dict[str, Any] = dict(user_record.custom_claims or {})
        existing_claims["role"] = role
        auth.set_custom_user_claims(uid, existing_claims, app=app)
    except FirebaseError as exc:
        logger.error("Failed to set role claim for uid=%s: %s", uid, exc)
        raise


def verify_firebase_id_token(token: str) -> dict[str, Any]:
    """Verify a Firebase ID token using the initialized Admin SDK.

    Raises:
        HTTPException 401: Token is invalid, expired, or revoked.
        HTTPException 503: Firebase Admin SDK / Auth service is unavailable.
    """
    if not token or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Firebase ID token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Fail closed if FastAPI startup has not initialized Firestore/Firebase.
    try:
        from .db.firestore_client import get_firestore_client
        get_firestore_client()
    except RuntimeError as exc:
        logger.error("Firebase not initialized during token verification: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication infrastructure is unavailable.",
        ) from exc

    settings = get_settings()
    app = get_app("autopack")

    try:
        claims = auth.verify_id_token(
            token,
            app=app,
            check_revoked=not settings.firebase_use_emulator,
        )
    except auth.RevokedIdTokenError as exc:
        logger.warning("Revoked Firebase ID token.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Firebase ID token has been revoked.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except auth.ExpiredIdTokenError as exc:
        logger.warning("Expired Firebase ID token.")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Firebase ID token has expired.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except auth.InvalidIdTokenError as exc:
        logger.warning("Invalid Firebase ID token: %s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Firebase ID token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except FirebaseError as exc:
        # Auth infrastructure issue — do NOT downgrade to anonymous
        logger.error("Firebase Admin SDK error during token verification: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is temporarily unavailable.",
        ) from exc
    except Exception as exc:
        # Unexpected failure — fail closed, never downgrade to anonymous
        logger.exception("Unexpected error during Firebase token verification")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token verification failed.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    uid = claims.get("uid")
    if not isinstance(uid, str) or not uid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Firebase token does not contain a valid user ID.",
        )

    role = str(claims.get("role", "customer")).lower()
    if role not in VALID_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account has an unrecognised role.",
        )

    return {
        "uid": uid,
        "email": claims.get("email"),
        "role": role,
        "claims": claims,
    }


async def get_optional_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> Optional[dict[str, Any]]:
    """Optionally resolve a Firebase Bearer token if provided.

    Returns:
        None if NO credential is supplied (anonymous access allowed).
        Authenticated user dict if the credential is valid.
        Raises HTTP 401 if a credential IS supplied but is invalid/expired/revoked.
        Raises HTTP 503 if Firebase is unavailable.

    NEVER returns None when a credential was supplied — an invalid credential
    must not silently downgrade to anonymous access.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        # No credential supplied at all — anonymous path allowed by callers
        return None

    # A credential WAS supplied: verify it. Any failure raises, not returns None.
    user = verify_firebase_id_token(credentials.credentials)
    request.state.firebase_user = user
    return user


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> dict[str, Any]:
    """Require a valid Firebase Bearer token and attach its identity to the request."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Firebase Bearer token required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = verify_firebase_id_token(credentials.credentials)
    request.state.firebase_user = user
    return user


def require_roles(*allowed_roles: str):
    """Build a dependency that restricts an endpoint to specified roles."""
    allowed = {role.lower() for role in allowed_roles}

    if not allowed or not allowed.issubset(VALID_ROLES):
        raise ValueError("require_roles received an invalid or empty role set.")

    async def role_dependency(
        user: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        if user["role"] not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Operation requires one of roles: {sorted(list(allowed))}. "
                    f"Your role is '{user['role']}'."
                ),
            )
        return user

    return role_dependency
