from __future__ import annotations

import uuid

import pytest

from backend.src.config.settings import get_settings
from backend.src.db.firestore_client import initialize_firestore_client


@pytest.fixture(scope="module")
def client():
    """Connect tests to the configured real Firestore instance."""
    return initialize_firestore_client(get_settings())


def test_wallet_initialization_once(client):
    """Verify initial balance and that existing wallets are never reset."""
    suffix = uuid.uuid4().hex
    customer_id = f"test-customer-{suffix}"
    topup_id = f"test-topup-{suffix}"

    try:
        first = client.get_or_create_wallet(customer_id)
        assert first["balance_paise"] == 1_000_000
        assert first["balance_inr"] == 10_000.0

        # Change the persisted balance using a real wallet transaction.
        client.top_up_wallet(customer_id, 500_000, topup_id)

        second = client.get_or_create_wallet(customer_id)
        assert second["balance_paise"] == 1_500_000
        assert second["version"] == 2

    finally:
        client._db.collection("wallets").document(customer_id).delete()
        client._db.collection("wallet_transactions").document(topup_id).delete()


def test_transactional_debit_and_idempotency(client):
    """Verify atomic debit and prevention of duplicate charges."""
    suffix = uuid.uuid4().hex
    customer_id = f"test-customer-{suffix}"
    transaction_id = f"test-debit-{suffix}"
    order_id = f"test-order-{suffix}"

    try:
        client.get_or_create_wallet(customer_id)

        first = client.transactional_debit(
            customer_id, transaction_id, order_id, 200_000
        )
        assert first == (True, "debited", 800_000)

        duplicate = client.transactional_debit(
            customer_id, transaction_id, order_id, 200_000
        )
        assert duplicate == (True, "already_committed", 800_000)

        wallet = client.get_or_create_wallet(customer_id)
        assert wallet["balance_paise"] == 800_000

    finally:
        client._db.collection("wallets").document(customer_id).delete()
        client._db.collection("wallet_transactions").document(transaction_id).delete()


def test_transactional_refund(client):
    """Verify refunds require an original debit and cannot over-credit."""
    suffix = uuid.uuid4().hex
    customer_id = f"test-customer-{suffix}"
    transaction_id = f"test-debit-{suffix}"
    refund_id = f"refund-{transaction_id}"
    order_id = f"test-order-{suffix}"

    try:
        client.get_or_create_wallet(customer_id)

        debit = client.transactional_debit(
            customer_id, transaction_id, order_id, 300_000
        )
        assert debit == (True, "debited", 700_000)

        first_refund = client.transactional_refund(
            customer_id, transaction_id, order_id, 300_000
        )
        assert first_refund == (True, 1_000_000)

        duplicate_refund = client.transactional_refund(
            customer_id, transaction_id, order_id, 300_000
        )
        assert duplicate_refund == (True, 1_000_000)

        wallet = client.get_or_create_wallet(customer_id)
        assert wallet["balance_paise"] == 1_000_000

    finally:
        client._db.collection("wallets").document(customer_id).delete()
        client._db.collection("wallet_transactions").document(transaction_id).delete()
        client._db.collection("wallet_transactions").document(refund_id).delete()


def test_notifications_queue(client):
    """Verify notifications persist and stable IDs prevent duplicate entries."""
    suffix = uuid.uuid4().hex
    customer_id = f"test-customer-{suffix}"
    notification_id = f"test-notification-{suffix}"

    try:
        first = client.queue_notification(
            customer_id,
            "Order Accepted",
            "Your order has been queued.",
            notification_id=notification_id,
        )

        duplicate = client.queue_notification(
            customer_id,
            "Order Accepted",
            "Your order has been queued.",
            notification_id=notification_id,
        )

        assert first["notification_id"] == notification_id
        assert duplicate["notification_id"] == notification_id

        notifications = client.get_notifications(customer_id)
        matching = [
            item for item in notifications
            if item["notification_id"] == notification_id
        ]

        assert len(matching) == 1
        assert matching[0]["title"] == "Order Accepted"

    finally:
        client._db.collection("notifications").document(notification_id).delete()
