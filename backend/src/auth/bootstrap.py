"""CLI utility and bootstrap script for creating authenticated test accounts in Firebase Auth Emulator."""
from __future__ import annotations

import argparse
import sys
import requests
from firebase_admin import auth, get_app

from ..config.settings import get_settings
from ..db.firestore_client import initialize_firestore_client


def bootstrap_account(role: str, email: str, password: str) -> dict:
    """Create or sign in to account in Firebase Auth Emulator and set role custom claims."""
    settings = get_settings()
    initialize_firestore_client(settings)
    app = get_app("autopack")

    auth_host = f"http://{settings.firebase_emulator_host}:{settings.firebase_auth_emulator_port}"

    # Sign up or sign in
    resp = requests.post(
        f"{auth_host}/identitytoolkit.googleapis.com/v1/accounts:signUp?key=fake-key",
        json={"email": email, "password": password, "returnSecureToken": True},
        timeout=10,
    )
    if resp.status_code == 200:
        data = resp.json()
        uid = data["localId"]
        action = "created"
    else:
        resp = requests.post(
            f"{auth_host}/identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=fake-key",
            json={"email": email, "password": password, "returnSecureToken": True},
            timeout=10,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Failed to authenticate with Auth Emulator: {resp.text}")
        data = resp.json()
        uid = data["localId"]
        action = "authenticated"

    # Set custom user claims for role
    auth.set_custom_user_claims(uid, {"role": role}, app=app)

    return {
        "status": "success",
        "action": action,
        "uid": uid,
        "email": email,
        "role": role,
    }


def main():
    parser = argparse.ArgumentParser(description="Bootstrap AutoPack accounts in Auth Emulator")
    parser.add_argument("--role", choices=["admin", "operator", "evaluator", "customer"], default="admin")
    parser.add_argument("--email", default="admin@autopack.test")
    parser.add_argument("--password", default="admin123456")
    args = parser.parse_args()

    try:
        res = bootstrap_account(args.role, args.email, args.password)
        print(f"Success: {res}")
    except Exception as e:
        print(f"Error bootstrapping account: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
