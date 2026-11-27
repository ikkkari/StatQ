import pytest
import datetime
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from backend.app.main import app
from backend.app.database import SessionLocal
from backend.app.models.models import ActivityLog
from backend.app.services.audit_service import get_event_category


def test_admin_full_audit_history_access(auth_client):
    """
    ADMIN has unrestricted visibility across all audit categories:
    CLINICAL, QUEUE, ROOMS, SIMULATION, SECURITY, ADMIN, and OTHER.
    """
    res = auth_client.get("/api/audit/logs?page=1&page_size=15")
    assert res.status_code == 200
    data = res.json()

    assert "items" in data
    assert data["page"] == 1
    assert data["page_size"] == 15
    assert data["total"] > 0
    assert len(data["items"]) <= 15

    # Check categories endpoint
    cat_res = auth_client.get("/api/audit/categories")
    assert cat_res.status_code == 200
    cats = cat_res.json()
    assert set(cats) == {"ADMIN", "CLINICAL", "OTHER", "QUEUE", "ROOMS", "SECURITY", "SIMULATION"}


def test_nurse_role_and_event_level_filtering(nurse_client):
    """
    NURSE role is authorized for CLINICAL, QUEUE, ROOMS, and SIMULATION.
    NURSE is strictly blocked from SECURITY and ADMIN audit logs.
    """
    # 1. Accessible categories succeed
    res_queue = nurse_client.get("/api/audit/logs?category=QUEUE")
    assert res_queue.status_code == 200

    res_clinical = nurse_client.get("/api/audit/logs?category=CLINICAL")
    assert res_clinical.status_code == 200

    res_rooms = nurse_client.get("/api/audit/logs?category=ROOMS")
    assert res_rooms.status_code == 200

    # 2. Blocked categories return 403 Forbidden
    res_security = nurse_client.get("/api/audit/logs?category=SECURITY")
    assert res_security.status_code == 403
    assert "Access denied" in res_security.json()["detail"]

    res_admin = nurse_client.get("/api/audit/logs?category=ADMIN")
    assert res_admin.status_code == 403
    assert "Access denied" in res_admin.json()["detail"]

    # 3. Blocked event type returns 403 Forbidden
    res_event = nurse_client.get("/api/audit/logs?event_type=USER_APPROVED")
    assert res_event.status_code == 403
    assert "Access denied" in res_event.json()["detail"]

    # 4. Nurse accessible categories endpoint returns restricted set
    cat_res = nurse_client.get("/api/audit/categories")
    assert cat_res.status_code == 200
    assert set(cat_res.json()) == {"CLINICAL", "QUEUE", "ROOMS", "SIMULATION"}


def test_front_desk_role_and_sanitization(front_desk_client):
    """
    FRONT_DESK role is restricted exclusively to permitted QUEUE intake/calls.
    Internal details and clinical notes must be sanitized (details=None).
    """
    # 1. Permitted QUEUE category succeeds
    res_queue = front_desk_client.get("/api/audit/logs?category=QUEUE")
    assert res_queue.status_code == 200
    data = res_queue.json()
    assert all(item["category"] == "QUEUE" for item in data["items"])

    # 2. Privacy sanitization: all items for FRONT_DESK must have details suppressed (None)
    assert all(item["details"] is None for item in data["items"]), "FRONT_DESK must never see internal/clinical details"

    # 3. Blocked categories return 403 Forbidden
    for blocked_cat in ["CLINICAL", "ROOMS", "SECURITY", "ADMIN", "SIMULATION", "OTHER"]:
        res_blocked = front_desk_client.get(f"/api/audit/logs?category={blocked_cat}")
        assert res_blocked.status_code == 403, f"Category {blocked_cat} must be blocked for FRONT_DESK"


def test_audit_immutability(auth_client):
    """
    Verifies that the audit log is strictly immutable:
    NO POST, PUT, PATCH, or DELETE endpoints exist under /api/audit.
    """
    post_res = auth_client.post("/api/audit/logs", json={"description": "Tampered Log"})
    assert post_res.status_code in [404, 405], "Audit log POST must not exist"

    put_res = auth_client.put("/api/audit/logs/1", json={"description": "Altered Log"})
    assert put_res.status_code in [404, 405], "Audit log PUT must not exist"

    patch_res = auth_client.patch("/api/audit/logs/1", json={"description": "Patched Log"})
    assert patch_res.status_code in [404, 405], "Audit log PATCH must not exist"

    del_res = auth_client.delete("/api/audit/logs/1")
    assert del_res.status_code in [404, 405], "Audit log DELETE must not exist"


def test_unknown_event_type_maps_to_other():
    """
    Verifies that an unmapped custom or historical event type maps to category 'OTHER'
    and is not incorrectly treated as CLINICAL.
    """
    category = get_event_category("CUSTOM_DSA_HEURISTIC_SEARCH")
    assert category == "OTHER"

    db = SessionLocal()
    try:
        custom_log = ActivityLog(
            timestamp=datetime.datetime.now(),
            event_type="CUSTOM_DSA_HEURISTIC_SEARCH",
            category=category,
            description="Testing unknown event classification"
        )
        db.add(custom_log)
        db.commit()
        db.refresh(custom_log)

        assert custom_log.category == "OTHER"

        db.delete(custom_log)
        db.commit()
    finally:
        db.close()


def test_dsa_activity_logs_compatibility(nurse_client):
    """
    Verifies that the existing /api/dsa/activity-logs endpoint remains functional,
    returning a flat list of ActivityLogResponse objects as expected by existing consumers.
    """
    res = nurse_client.get("/api/dsa/activity-logs?limit=20")
    assert res.status_code == 200
    logs = res.json()
    assert isinstance(logs, list)
    assert len(logs) <= 20
    if len(logs) > 0:
        first = logs[0]
        assert "id" in first
        assert "event_type" in first
        assert "category" in first
        assert "description" in first
