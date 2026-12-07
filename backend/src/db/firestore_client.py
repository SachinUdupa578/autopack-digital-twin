"""Firebase Firestore persistence for AutoPack.

Normal application operation always uses a real Firestore connection.
There is no automatic in-memory or SQLite fallback.

Development uses the Firebase Emulator Suite. Production uses
Application Default Credentials configured outside the source code.
"""
from __future__ import annotations

import logging
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

import firebase_admin
from firebase_admin import credentials as admin_credentials
from google.api_core.exceptions import AlreadyExists, Conflict
from google.auth.credentials import AnonymousCredentials

logger = logging.getLogger(__name__)

try:
    from firebase_admin import firestore as firebase_firestore
    from google.cloud.firestore_v1.base_query import FieldFilter
    _USE_REST_FIRESTORE = False
except ImportError as _grpc_err:
    logger.warning(
        "Native gRPC Firestore unavailable (%s); using official Firestore v1 REST transport.",
        _grpc_err,
    )
    from .firestore_rest import RestFirestoreDb, rest_transactional

    _USE_REST_FIRESTORE = True

    class _CompatFirestoreNamespace:
        transactional = staticmethod(rest_transactional)

        @staticmethod
        def client(app: Any = None) -> RestFirestoreDb:
            project_id = getattr(app, "project_id", None) or os.environ.get("AUTOPACK_FIREBASE_PROJECT_ID", "autopack-demo")
            return RestFirestoreDb(project_id=project_id)

    firebase_firestore = _CompatFirestoreNamespace()  # type: ignore[assignment]

    @dataclass
    class FieldFilter:  # type: ignore[no-redef]
        field_path: str
        op_string: str
        value: Any


_APP_NAME = "autopack"
_global_firestore: Optional["FirestoreClient"] = None


class _EmulatorCredentials(admin_credentials.Base):
    """Anonymous credentials for the local Firebase Emulator Suite."""

    def get_credential(self) -> AnonymousCredentials:
        return AnonymousCredentials()


class FirestoreClient:
    """Persists AutoPack customer, wallet, order, and notification data."""

    def __init__(self, db: Any, project_id: str) -> None:
        if db is None:
            raise ValueError("A real Firestore client is required.")

        self._db = db
        self.project_id = project_id

    @staticmethod
    def _validate_id(value: str, field_name: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} must be a non-empty string.")
        if "/" in value:
            raise ValueError(f"{field_name} cannot contain '/'.")
        return value

    @staticmethod
    def _new_wallet(customer_id: str, initial_balance_paise: int) -> dict:
        if initial_balance_paise < 0:
            raise ValueError("Initial wallet balance cannot be negative.")

        now = time.time()
        return {
            "customer_id": customer_id,
            "balance_paise": int(initial_balance_paise),
            "balance_inr": int(initial_balance_paise) / 100,
            "created_at": now,
            "updated_at": now,
            "version": 1,
        }

    def verify_connection(self) -> None:
        """Raise an exception if Firestore cannot be reached."""
        self._db.collection("_autopack_system").limit(1).get(timeout=10)

    def register_customer(
        self,
        customer_id: str,
        email: str = "",
        display_name: str = "",
    ) -> dict:
        """Create or return a customer profile and initialize their wallet."""
        customer_id = self._validate_id(customer_id, "customer_id")
        customer_ref = self._db.collection("customers").document(customer_id)

        existing = customer_ref.get().to_dict() or {}
        now = time.time()

        customer = {
            "customer_id": customer_id,
            "email": email or existing.get("email") or f"{customer_id}@autopack.local",
            "display_name": display_name or existing.get("display_name") or customer_id,
            "created_at": existing.get("created_at", now),
            "updated_at": now,
            "status": existing.get("status", "ACTIVE"),
        }

        customer_ref.set(customer, merge=True)
        self.get_or_create_wallet(customer_id)

        return customer

    def get_or_create_wallet(
        self,
        customer_id: str,
        initial_balance_paise: int = 1_000_000,
    ) -> dict:
        """Initialize a wallet exactly once using a Firestore transaction."""
        customer_id = self._validate_id(customer_id, "customer_id")
        if initial_balance_paise < 0:
            raise ValueError("Initial wallet balance cannot be negative.")

        wallet_ref = self._db.collection("wallets").document(customer_id)
        transaction = self._db.transaction()

        @firebase_firestore.transactional
        def create_if_missing(tx):
            snapshot = wallet_ref.get(transaction=tx)

            if snapshot.exists:
                return snapshot.to_dict()

            wallet = self._new_wallet(customer_id, initial_balance_paise)
            tx.set(wallet_ref, wallet)
            return wallet

        result = create_if_missing(transaction)
        return dict(result)

    def top_up_wallet(
        self,
        customer_id: str,
        amount_paise: int,
        transaction_id: Optional[str] = None,
    ) -> int:
        """Credit a wallet atomically and record the top-up."""
        customer_id = self._validate_id(customer_id, "customer_id")
        if not isinstance(amount_paise, int) or amount_paise <= 0:
            raise ValueError("Top-up amount must be a positive integer in paise.")

        transaction_id = transaction_id or f"topup-{uuid.uuid4().hex}"
        transaction_id = self._validate_id(transaction_id, "transaction_id")

        wallet_ref = self._db.collection("wallets").document(customer_id)
        tx_ref = self._db.collection("wallet_transactions").document(transaction_id)
        transaction = self._db.transaction()

        @firebase_firestore.transactional
        def apply_top_up(tx):
            tx_snapshot = tx_ref.get(transaction=tx)
            wallet_snapshot = wallet_ref.get(transaction=tx)

            if tx_snapshot.exists:
                previous = tx_snapshot.to_dict()
                if (
                    previous.get("type") != "TOP_UP"
                    or previous.get("customer_id") != customer_id
                    or previous.get("amount_paise") != amount_paise
                ):
                    raise ValueError("Top-up transaction ID was already used.")

                if not wallet_snapshot.exists:
                    raise RuntimeError("Wallet is missing for an existing top-up.")

                return int(wallet_snapshot.to_dict()["balance_paise"])

            wallet = (
                wallet_snapshot.to_dict()
                if wallet_snapshot.exists
                else self._new_wallet(customer_id, 1_000_000)
            )

            balance = int(wallet["balance_paise"]) + amount_paise
            now = time.time()

            wallet.update({
                "balance_paise": balance,
                "balance_inr": balance / 100,
                "updated_at": now,
                "version": int(wallet.get("version", 0)) + 1,
            })

            tx.set(wallet_ref, wallet)
            tx.set(tx_ref, {
                "transaction_id": transaction_id,
                "customer_id": customer_id,
                "amount_paise": amount_paise,
                "type": "TOP_UP",
                "timestamp": now,
            })

            return balance

        return apply_top_up(transaction)

    def transactional_debit(
        self,
        customer_id: str,
        transaction_id: str,
        order_id: str,
        amount_paise: int,
    ) -> tuple[bool, str, int]:
        """Atomically debit a wallet with transaction-ID idempotency."""
        customer_id = self._validate_id(customer_id, "customer_id")
        transaction_id = self._validate_id(transaction_id, "transaction_id")
        order_id = self._validate_id(order_id, "order_id")

        if not isinstance(amount_paise, int) or amount_paise <= 0:
            raise ValueError("Debit amount must be a positive integer in paise.")

        wallet_ref = self._db.collection("wallets").document(customer_id)
        tx_ref = self._db.collection("wallet_transactions").document(transaction_id)
        transaction = self._db.transaction()

        @firebase_firestore.transactional
        def apply_debit(tx):
            tx_snapshot = tx_ref.get(transaction=tx)
            wallet_snapshot = wallet_ref.get(transaction=tx)

            wallet = (
                wallet_snapshot.to_dict()
                if wallet_snapshot.exists
                else self._new_wallet(customer_id, 1_000_000)
            )
            current_balance = int(wallet["balance_paise"])

            if tx_snapshot.exists:
                previous = tx_snapshot.to_dict()
                matches = (
                    previous.get("type") == "DEBIT"
                    and previous.get("customer_id") == customer_id
                    and previous.get("order_id") == order_id
                    and previous.get("amount_paise") == amount_paise
                )

                if not matches:
                    return False, "transaction_id_conflict", current_balance

                if not wallet_snapshot.exists:
                    raise RuntimeError("Wallet is missing for an existing debit.")

                return True, "already_committed", current_balance

            if current_balance < amount_paise:
                if not wallet_snapshot.exists:
                    tx.set(wallet_ref, wallet)
                return (
                    False,
                    f"insufficient_funds: required {amount_paise}, "
                    f"available {current_balance}",
                    current_balance,
                )

            now = time.time()
            new_balance = current_balance - amount_paise

            wallet.update({
                "balance_paise": new_balance,
                "balance_inr": new_balance / 100,
                "updated_at": now,
                "version": int(wallet.get("version", 0)) + 1,
            })

            tx.set(wallet_ref, wallet)
            tx.set(tx_ref, {
                "transaction_id": transaction_id,
                "customer_id": customer_id,
                "order_id": order_id,
                "amount_paise": amount_paise,
                "type": "DEBIT",
                "timestamp": now,
            })

            return True, "debited", new_balance

        return apply_debit(transaction)

    def transactional_refund(
        self,
        customer_id: str,
        transaction_id: str,
        order_id: str,
        amount_paise: int,
        reason: str = "Order cancellation refund",
    ) -> tuple[bool, int]:
        """Refund a verified debit exactly once using a Firestore transaction."""
        customer_id = self._validate_id(customer_id, "customer_id")
        transaction_id = self._validate_id(transaction_id, "transaction_id")
        order_id = self._validate_id(order_id, "order_id")

        if not isinstance(amount_paise, int) or amount_paise <= 0:
            raise ValueError("Refund amount must be a positive integer in paise.")

        refund_id = f"refund-{transaction_id}"
        wallet_ref = self._db.collection("wallets").document(customer_id)
        debit_ref = self._db.collection("wallet_transactions").document(transaction_id)
        refund_ref = self._db.collection("wallet_transactions").document(refund_id)
        transaction = self._db.transaction()

        @firebase_firestore.transactional
        def apply_refund(tx):
            refund_snapshot = refund_ref.get(transaction=tx)
            debit_snapshot = debit_ref.get(transaction=tx)
            wallet_snapshot = wallet_ref.get(transaction=tx)

            current_balance = (
                int(wallet_snapshot.to_dict()["balance_paise"])
                if wallet_snapshot.exists
                else 0
            )

            if refund_snapshot.exists:
                previous_refund = refund_snapshot.to_dict()
                matches = (
                    previous_refund.get("type") == "REFUND"
                    and previous_refund.get("customer_id") == customer_id
                    and previous_refund.get("order_id") == order_id
                    and previous_refund.get("amount_paise") == amount_paise
                )

                if not matches:
                    return False, current_balance

                if not wallet_snapshot.exists:
                    raise RuntimeError("Wallet is missing for an existing refund.")

                return True, current_balance

            if not debit_snapshot.exists or not wallet_snapshot.exists:
                return False, current_balance

            original_debit = debit_snapshot.to_dict()
            valid_debit = (
                original_debit.get("type") == "DEBIT"
                and original_debit.get("customer_id") == customer_id
                and original_debit.get("order_id") == order_id
                and original_debit.get("amount_paise") == amount_paise
            )

            if not valid_debit:
                return False, current_balance

            wallet = wallet_snapshot.to_dict()
            new_balance = current_balance + amount_paise
            now = time.time()

            wallet.update({
                "balance_paise": new_balance,
                "balance_inr": new_balance / 100,
                "updated_at": now,
                "version": int(wallet.get("version", 0)) + 1,
            })

            tx.set(wallet_ref, wallet)
            tx.set(refund_ref, {
                "transaction_id": refund_id,
                "original_transaction_id": transaction_id,
                "customer_id": customer_id,
                "order_id": order_id,
                "amount_paise": amount_paise,
                "type": "REFUND",
                "reason": reason,
                "timestamp": now,
            })

            return True, new_balance

        return apply_refund(transaction)

    def transactional_credit(
        self,
        customer_id: str,
        idempotency_key: str,
        amount_paise: int,
    ) -> dict:
        """Credit a wallet atomically with idempotency_key deduplication.

        Returns:
            {"status": "ok", "new_balance_paise": int, "idempotency_key": str}
            {"status": "conflict", "detail": str}  — key used with a different amount
        """
        customer_id = self._validate_id(customer_id, "customer_id")
        idempotency_key = self._validate_id(idempotency_key, "idempotency_key")

        if not isinstance(amount_paise, int) or amount_paise <= 0:
            raise ValueError("amount_paise must be a positive integer.")

        # Ensure wallet exists before entering the transaction
        self.get_or_create_wallet(customer_id)

        wallet_ref = self._db.collection("wallets").document(customer_id)
        tx_ref = self._db.collection("wallet_transactions").document(idempotency_key)
        transaction = self._db.transaction()

        @firebase_firestore.transactional
        def apply_credit(tx):
            tx_snapshot = tx_ref.get(transaction=tx)
            wallet_snapshot = wallet_ref.get(transaction=tx)

            wallet = (
                wallet_snapshot.to_dict()
                if wallet_snapshot.exists
                else self._new_wallet(customer_id, 1_000_000)
            )
            current_balance = int(wallet["balance_paise"])

            if tx_snapshot.exists:
                previous = tx_snapshot.to_dict()
                same_amount = (
                    previous.get("type") == "CREDIT"
                    and previous.get("customer_id") == customer_id
                    and previous.get("amount_paise") == amount_paise
                )
                if same_amount:
                    return {"status": "ok", "new_balance_paise": current_balance, "idempotency_key": idempotency_key}
                else:
                    return {"status": "conflict", "detail": "Idempotency key already used with different amount"}

            now = time.time()
            new_balance = current_balance + amount_paise

            wallet.update({
                "balance_paise": new_balance,
                "balance_inr": new_balance / 100,
                "updated_at": now,
                "version": int(wallet.get("version", 0)) + 1,
            })

            tx.set(wallet_ref, wallet)
            tx.set(tx_ref, {
                "transaction_id": idempotency_key,
                "customer_id": customer_id,
                "amount_paise": amount_paise,
                "type": "CREDIT",
                "timestamp": now,
            })

            return {"status": "ok", "new_balance_paise": new_balance, "idempotency_key": idempotency_key}

        return apply_credit(transaction)

    def persist_order(self, order_doc: dict) -> None:
        """Create or replace an order document."""
        if not isinstance(order_doc, dict) or not order_doc.get("order_id"):
            raise ValueError("Order document must contain order_id.")

        order_id = self._validate_id(str(order_doc["order_id"]), "order_id")
        self._db.collection("orders").document(order_id).set(dict(order_doc))

    def update_order(self, order_doc: dict) -> None:
        """Update fields on an existing order document."""
        if not isinstance(order_doc, dict) or not order_doc.get("order_id"):
            raise ValueError("Order document must contain order_id.")

        order_id = self._validate_id(str(order_doc["order_id"]), "order_id")
        self._db.collection("orders").document(order_id).set(
            dict(order_doc),
            merge=True,
        )

    def get_order(self, order_id: str) -> Optional[dict]:
        """Fetch one order, returning None if it does not exist."""
        order_id = self._validate_id(order_id, "order_id")
        snapshot = self._db.collection("orders").document(order_id).get()

        if not snapshot.exists:
            return None

        result = snapshot.to_dict()
        result.setdefault("order_id", snapshot.id)
        return result

    def list_orders(self, customer_id: Optional[str] = None) -> list[dict]:
        """Return persisted orders, optionally filtered by customer."""
        collection = self._db.collection("orders")

        if customer_id is not None:
            customer_id = self._validate_id(customer_id, "customer_id")
            collection = collection.where(filter=FieldFilter("customer_id", "==", customer_id))

        results = []
        for snapshot in collection.stream():
            order = snapshot.to_dict()
            order.setdefault("order_id", snapshot.id)
            results.append(order)

        return results

    def list_wallets(self) -> list[dict]:
        """Return persisted wallet documents."""
        results = []

        for snapshot in self._db.collection("wallets").stream():
            wallet = snapshot.to_dict()
            wallet.setdefault("customer_id", snapshot.id)
            results.append(wallet)

        return results

    def queue_notification(
        self,
        customer_id: str,
        title: str,
        message: str,
        notification_id: Optional[str] = None,
    ) -> dict:
        """Persist a notification; a supplied ID makes enqueueing idempotent."""
        customer_id = self._validate_id(customer_id, "customer_id")
        notification_id = notification_id or uuid.uuid4().hex
        notification_id = self._validate_id(notification_id, "notification_id")

        notification = {
            "notification_id": notification_id,
            "customer_id": customer_id,
            "title": title,
            "message": message,
            "timestamp": time.time(),
        }

        ref = self._db.collection("notifications").document(notification_id)

        try:
            ref.create(notification)
            return notification
        except (AlreadyExists, Conflict):
            existing = ref.get().to_dict() or {}
            if (
                existing.get("customer_id") != customer_id
                or existing.get("title") != title
                or existing.get("message") != message
            ):
                raise ValueError("Notification ID was already used.")
            return existing

    def get_notifications(self, customer_id: str) -> list[dict]:
        """Return a customer's persisted notifications in timestamp order."""
        customer_id = self._validate_id(customer_id, "customer_id")

        results = []
        query = self._db.collection("notifications").where(
            filter=FieldFilter("customer_id", "==", customer_id)
        )

        for snapshot in query.stream():
            notification = snapshot.to_dict()
            notification.setdefault("notification_id", snapshot.id)
            results.append(notification)

        results.sort(key=lambda item: item.get("timestamp", 0))
        return results


def initialize_firestore_client(settings=None) -> FirestoreClient:
    """Initialize and verify the application's real Firestore connection."""
    global _global_firestore

    if _global_firestore is not None:
        return _global_firestore

    if settings is None:
        from ..config.settings import get_settings
        settings = get_settings()

    project_id = settings.firebase_project_id
    if not project_id:
        raise RuntimeError("AUTOPACK_FIREBASE_PROJECT_ID is required.")

    if settings.firebase_use_emulator:
        host = settings.firebase_emulator_host.strip()

        if not host:
            raise RuntimeError("Firebase Emulator host is empty.")

        if host.count(":") == 1 and host.rsplit(":", 1)[1].isdigit():
            firestore_host = host
            auth_host = host
        else:
            firestore_host = f"{host}:{settings.firebase_firestore_emulator_port}"
            auth_host = f"{host}:{settings.firebase_auth_emulator_port}"

        os.environ["FIRESTORE_EMULATOR_HOST"] = firestore_host
        os.environ["FIREBASE_AUTH_EMULATOR_HOST"] = auth_host

        credential = _EmulatorCredentials()
    else:
        os.environ.pop("FIRESTORE_EMULATOR_HOST", None)
        os.environ.pop("FIREBASE_AUTH_EMULATOR_HOST", None)
        credential = admin_credentials.ApplicationDefault()

    try:
        try:
            app = firebase_admin.get_app(_APP_NAME)
        except ValueError:
            app = firebase_admin.initialize_app(
                credential=credential,
                options={"projectId": project_id},
                name=_APP_NAME,
            )

        if app.project_id != project_id:
            raise RuntimeError(
                f"Firebase app project mismatch: expected {project_id}, "
                f"got {app.project_id}."
            )

        db = firebase_firestore.client(app=app)
        client = FirestoreClient(db=db, project_id=project_id)
        client.verify_connection()

    except Exception as exc:
        raise RuntimeError(
            "Could not initialize or reach Firebase Firestore "
            f"for project '{project_id}'. Check emulator status or production "
            "Application Default Credentials. No in-memory fallback is enabled."
        ) from exc

    _global_firestore = client
    return client


def set_firestore_client_for_testing(client: Optional[FirestoreClient]) -> None:
    """Explicit dependency injection hook for tests; never used as a fallback."""
    global _global_firestore
    _global_firestore = client


def get_firestore_client() -> FirestoreClient:
    """Return the initialized client, failing if application startup skipped it."""
    if _global_firestore is None:
        raise RuntimeError(
            "Firestore has not been initialized. "
            "Initialize it during the FastAPI application lifespan."
        )

    return _global_firestore