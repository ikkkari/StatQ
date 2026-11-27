import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.main import app
from backend.app.database import SessionLocal
from backend.app.models.models import User, Notification, Patient
from backend.app.schemas.schemas import PatientCreate
from backend.app.services.patient_service import register_patient
from backend.app.services.auth_service import create_user
from backend.app.services.notification_service import (
    create_notification,
    create_role_notifications,
    get_unread_count,
    dispatch_notifications
)
from backend.app.websocket.manager import manager
from backend.app.core.config import settings
from backend.tests.conftest import get_auth_tokens


def test_notification_creation_and_role_recipient_targeting(admin_user, nurse_user, front_desk_user):
    """
    Verifies that high-acuity intake generates notifications specifically targeted
    to ADMIN and NURSE roles, while FRONT_DESK does not receive clinical alerts.
    """
    db = SessionLocal()
    try:
        # Initial unread counts
        admin_unread_before = get_unread_count(db, admin_user.id)
        nurse_unread_before = get_unread_count(db, nurse_user.id)
        frontdesk_unread_before = get_unread_count(db, front_desk_user.id)

        # Register a Critical Severity 1 patient
        p_in = PatientCreate(
            full_name="Targeted Critical Patient",
            age=55,
            sex="Male",
            original_severity=1,
            chief_complaint="Acute severe cardiac arrest with CPR in progress",
            assigned_nurse="Nurse Intensive"
        )
        pt = register_patient(db, p_in, is_simulated=False)

        # Check unread counts
        admin_unread_after = get_unread_count(db, admin_user.id)
        nurse_unread_after = get_unread_count(db, nurse_user.id)
        frontdesk_unread_after = get_unread_count(db, front_desk_user.id)

        assert admin_unread_after > admin_unread_before, "Admin must receive high-acuity alert"
        assert nurse_unread_after > nurse_unread_before, "Nurse must receive high-acuity alert"
        assert frontdesk_unread_after == frontdesk_unread_before, "Front Desk must NOT receive clinical alert"

        # Verify notification contents
        admin_notif = db.query(Notification).filter(
            Notification.user_id == admin_user.id,
            Notification.patient_id == pt.id
        ).order_by(Notification.id.desc()).first()

        assert admin_notif is not None
        assert admin_notif.notification_type == "CRITICAL"
        assert admin_notif.category == "CLINICAL"
        assert admin_notif.is_simulated is False
        assert pt.id in admin_notif.message
    finally:
        db.close()


def test_notification_ownership_isolation(auth_client, nurse_client, admin_user, nurse_user):
    """
    Verifies strict notification ownership:
    - User A can only list their own notifications.
    - User B cannot see or mark User A's notifications as read.
    """
    db = SessionLocal()
    try:
        # Create a notification specifically for nurse_user
        nurse_notif = create_notification(
            db=db,
            user_id=nurse_user.id,
            title="Private Nurse Schedule Update",
            message="Your shift assignment has been updated.",
            notification_type="INFO",
            category="ADMIN"
        )
        notif_id = nurse_notif.id

        # 1. Nurse client must see their notification
        nurse_res = nurse_client.get("/api/notifications")
        assert nurse_res.status_code == 200
        nurse_data = nurse_res.json()
        assert any(item["id"] == notif_id for item in nurse_data["items"])

        # 2. Admin client must NOT see Nurse's private notification
        admin_res = auth_client.get("/api/notifications")
        assert admin_res.status_code == 200
        admin_data = admin_res.json()
        assert not any(item["id"] == notif_id for item in admin_data["items"])

        # 3. Admin attempting to mark Nurse's notification as read is rejected with 404
        hack_res = auth_client.patch(f"/api/notifications/{notif_id}/read")
        assert hack_res.status_code == 404
        assert "not found" in hack_res.json()["detail"].lower()

        # 4. Nurse can mark their own notification as read
        mark_res = nurse_client.patch(f"/api/notifications/{notif_id}/read")
        assert mark_res.status_code == 200
        assert mark_res.json()["is_read"] is True
        assert mark_res.json()["read_at"] is not None
    finally:
        db.close()


def test_notification_read_unread_counts_and_bulk_read(nurse_client, nurse_user):
    """
    Tests unread counts, individual read, and bulk mark-all-read.
    """
    db = SessionLocal()
    try:
        # Create two notifications for nurse
        n1 = create_notification(db=db, user_id=nurse_user.id, title="Alert 1", message="M1", category="QUEUE")
        n2 = create_notification(db=db, user_id=nurse_user.id, title="Alert 2", message="M2", category="QUEUE")

        # Check unread count
        count_res = nurse_client.get("/api/notifications/unread-count")
        assert count_res.status_code == 200
        initial_unread = count_res.json()["unread_count"]
        assert initial_unread >= 2

        # Mark n1 read
        read_res = nurse_client.patch(f"/api/notifications/{n1.id}/read")
        assert read_res.status_code == 200
        assert read_res.json()["is_read"] is True

        # Unread count should decrease by 1
        count_res2 = nurse_client.get("/api/notifications/unread-count")
        assert count_res2.json()["unread_count"] == initial_unread - 1

        # Mark all as read
        bulk_res = nurse_client.post("/api/notifications/mark-all-read")
        assert bulk_res.status_code == 200
        assert bulk_res.json()["marked_count"] >= 1

        # Final unread count must be 0
        count_res3 = nurse_client.get("/api/notifications/unread-count")
        assert count_res3.json()["unread_count"] == 0
    finally:
        db.close()


def test_notification_deduplication_protection(admin_user):
    """
    Verifies that retrying or repeating the same operational alert within
    the deduplication window does not spawn redundant notification rows.
    """
    db = SessionLocal()
    try:
        n1 = create_notification(
            db=db,
            user_id=admin_user.id,
            title="Deduplication Test Alert",
            message="Test message payload",
            patient_id="PT-DEDUP-01",
            deduplicate_window_seconds=10
        )
        n2 = create_notification(
            db=db,
            user_id=admin_user.id,
            title="Deduplication Test Alert",
            message="Test message payload",
            patient_id="PT-DEDUP-01",
            deduplicate_window_seconds=10
        )
        assert n1.id == n2.id, "Second call must return existing notification within deduplication window"
    finally:
        db.close()


def test_transaction_rollback_prevents_notification_persistence():
    """
    Verifies that if an operational transaction fails or rolls back,
    no notification records are persisted in the database.
    """
    db = SessionLocal()
    try:
        # Create dedicated test user
        temp_user = create_user(
            db=db,
            username="rollback_notif_user",
            email="rollback_notif@test.statq.internal",
            password="Password123!",
            full_name="Rollback User",
            role="NURSE",
            status="APPROVED"
        )
        initial_notifs = db.query(Notification).filter(Notification.user_id == temp_user.id).count()

        # Simulate transaction failure: create uncommitted notification and roll back
        try:
            create_notification(
                db=db,
                user_id=temp_user.id,
                title="Uncommitted Rollback Alert",
                message="Should never persist",
                commit=False
            )
            # Simulate fatal database crash before commit
            raise RuntimeError("Simulated Database Crash Before Commit")
        except RuntimeError:
            db.rollback()

        # Check that notification count did NOT increase
        final_notifs = db.query(Notification).filter(Notification.user_id == temp_user.id).count()
        assert final_notifs == initial_notifs, "Rolled-back transaction must leave notification table untouched"
    finally:
        db.close()


def test_websocket_user_targeting_and_isolation(admin_user, nurse_user):
    """
    Verifies that WebSockets authenticate and register active connections with correct user metadata.
    """
    with TestClient(app) as client:
        admin_token, _ = get_auth_tokens(admin_user.id)
        client.cookies.set(settings.COOKIE_NAME, admin_token)

        with client.websocket_connect("/ws") as admin_ws:
            assert admin_ws is not None
            with manager._lock:
                admin_conns = [ws for ws, meta in manager._connection_meta.items() if meta.get("user_id") == admin_user.id]
                assert len(admin_conns) > 0
                assert manager._connection_meta[admin_conns[0]]["role"] == "ADMIN"
