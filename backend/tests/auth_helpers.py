"""Helper module for generating authentic Firebase test tokens against Auth Emulator."""
from __future__ import annotations

import uuid
from typing import Optional, Tuple
import requests
from firebase_admin import auth, get_app

from backend.src.config.settings import get_settings
from backend.src.db.firestore_client import initialize_firestore_client

_TOKEN_CACHE: dict[str, tuple[str, str]] = {}


def get_test_token(role: str = "customer", suffix: Optional[str] = None) -> Tuple[str, str]:
    """Retrieve or mint a real Firebase ID token with custom claims from Auth Emulator."""
    cache_key = f"{role}_{suffix or 'default'}"
    if cache_key in _TOKEN_CACHE:
        return _TOKEN_CACHE[cache_key]

    settings = get_settings()
    initialize_firestore_client(settings)
    app = get_app("autopack")

    user_suffix = suffix or uuid.uuid4().hex[:8]
    email = f"user_{role}_{user_suffix}@autopack.test"
    password = "test-password-123"

    auth_host = f"http://{settings.firebase_emulator_host}:{settings.firebase_auth_emulator_port}"

    # Sign up or sign in
    resp = requests.post(
        f"{auth_host}/identitytoolkit.googleapis.com/v1/accounts:signUp?key=fake-key",
        json={"email": email, "password": password, "returnSecureToken": True},
        timeout=10,
    )
    if resp.status_code == 200:
        uid = resp.json()["localId"]
    else:
        resp = requests.post(
            f"{auth_host}/identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=fake-key",
            json={"email": email, "password": password, "returnSecureToken": True},
            timeout=10,
        )
        uid = resp.json()["localId"]

    # Assign role claim if not default customer
    if role != "customer":
        auth.set_custom_user_claims(uid, {"role": role}, app=app)
        resp = requests.post(
            f"{auth_host}/identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=fake-key",
            json={"email": email, "password": password, "returnSecureToken": True},
            timeout=10,
        )

    id_token = resp.json()["idToken"]
    _TOKEN_CACHE[cache_key] = (uid, id_token)
    return uid, id_token


def get_test_headers(role: str = "customer", suffix: Optional[str] = None) -> dict[str, str]:
    """Return HTTP headers with a valid Bearer token."""
    _, token = get_test_token(role, suffix)
    return {"Authorization": f"Bearer {token}"}
