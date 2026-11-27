import datetime
from typing import Optional, List
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models.models import User
from backend.app.schemas.audit import AuditHistoryResponse
from backend.app.services.audit_service import (
    get_audit_history,
    get_accessible_categories,
    get_accessible_event_types,
)
from backend.app.dependencies.auth import get_current_approved_user

router = APIRouter(prefix="/api/audit", tags=["Audit & Compliance"])


@router.get("/logs", response_model=AuditHistoryResponse)
def list_audit_logs(
    page: int = Query(1, ge=1, description="Page number starting at 1"),
    page_size: int = Query(20, ge=1, le=100, description="Items per page"),
    category: Optional[str] = Query(None, description="Category filter (CLINICAL, QUEUE, ROOMS, SIMULATION, SECURITY, ADMIN, OTHER)"),
    event_type: Optional[str] = Query(None, description="Event type filter"),
    patient_id: Optional[str] = Query(None, description="Patient ID filter"),
    user_id: Optional[str] = Query(None, description="User ID filter"),
    start_time: Optional[datetime.datetime] = Query(None, description="ISO timestamp filter (from)"),
    end_time: Optional[datetime.datetime] = Query(None, description="ISO timestamp filter (to)"),
    search: Optional[str] = Query(None, description="Search term for description"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_approved_user)
):
    """
    Retrieves paginated audit log entries with strict role-based and event-level visibility:
    - ADMIN: Full access across all categories (CLINICAL, QUEUE, ROOMS, SIMULATION, SECURITY, ADMIN, OTHER).
    - NURSE: Access to CLINICAL, QUEUE, ROOMS, and SIMULATION events.
    - FRONT_DESK: Restricted exclusively to permitted intake and queue events; internal details sanitized.
    Read-only endpoint: mutation or deletion of audit logs is strictly prohibited.
    """
    return get_audit_history(
        db=db,
        current_user=current_user,
        page=page,
        page_size=page_size,
        category=category,
        event_type=event_type,
        patient_id=patient_id,
        user_id=user_id,
        start_time=start_time,
        end_time=end_time,
        search=search
    )


@router.get("/categories", response_model=List[str])
def list_accessible_categories(
    current_user: User = Depends(get_current_approved_user)
):
    """
    Returns the list of audit categories authorized for the current user's role.
    """
    return get_accessible_categories(current_user.role)


@router.get("/event-types", response_model=List[str])
def list_accessible_event_types(
    current_user: User = Depends(get_current_approved_user)
):
    """
    Returns the list of audit event types authorized for the current user's role.
    """
    return get_accessible_event_types(current_user.role)
