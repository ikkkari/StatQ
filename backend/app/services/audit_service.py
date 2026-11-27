import math
import datetime
from typing import Optional, List, Dict, Set, Any
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func

from backend.app.models.models import ActivityLog, User
from backend.app.schemas.audit import AuditLogResponse, AuditHistoryResponse


EVENT_TYPE_TO_CATEGORY: Dict[str, str] = {
    "QUEUE_PUSH": "QUEUE",
    "QUEUE_POP": "QUEUE",
    "PRIORITY_AGED": "QUEUE",
    "PATIENT_UPDATED": "CLINICAL",
    "ROOM_ASSIGNED": "ROOMS",
    "TREATMENT_COMPLETE": "ROOMS",
    "SIMULATION_PATIENTS_GENERATED": "SIMULATION",
    "SIMULATION_TIME_ADVANCED": "SIMULATION",
    "SIMULATION_RESET": "SIMULATION",
    "USER_REGISTERED": "SECURITY",
    "USER_SESSIONS_REVOKED": "SECURITY",
    "USER_APPROVED": "ADMIN",
    "USER_REJECTED": "ADMIN",
    "USER_SUSPENDED": "ADMIN",
    "SETTINGS_UPDATED": "ADMIN",
}


def get_event_category(event_type: str) -> str:
    """
    Maps an event type string to its standardized audit category.
    Unknown historical or custom event types map to 'OTHER'.
    """
    if event_type in EVENT_TYPE_TO_CATEGORY:
        return EVENT_TYPE_TO_CATEGORY[event_type]
    if event_type.startswith("SIMULATION_"):
        return "SIMULATION"
    if event_type.startswith("USER_"):
        return "ADMIN"
    return "OTHER"


# Role-based category access permissions
ROLE_ALLOWED_CATEGORIES: Dict[str, Set[str]] = {
    "ADMIN": {"CLINICAL", "QUEUE", "ROOMS", "SIMULATION", "SECURITY", "ADMIN", "OTHER"},
    "NURSE": {"CLINICAL", "QUEUE", "ROOMS", "SIMULATION"},
    "FRONT_DESK": {"QUEUE"},
}

# Fine-grained event-level allowlists
ROLE_ALLOWED_EVENTS: Dict[str, Optional[Set[str]]] = {
    "ADMIN": None, # None indicates all events permitted
    "NURSE": {
        "QUEUE_PUSH", "QUEUE_POP", "PRIORITY_AGED",
        "PATIENT_UPDATED",
        "ROOM_ASSIGNED", "TREATMENT_COMPLETE",
        "SIMULATION_PATIENTS_GENERATED", "SIMULATION_TIME_ADVANCED", "SIMULATION_RESET",
    },
    "FRONT_DESK": {
        "QUEUE_PUSH", "QUEUE_POP",
    },
}


def get_accessible_categories(role: str) -> List[str]:
    """Returns sorted list of audit categories authorized for role."""
    return sorted(list(ROLE_ALLOWED_CATEGORIES.get(role, set())))


def get_accessible_event_types(role: str) -> List[str]:
    """Returns sorted list of event types authorized for role."""
    events = ROLE_ALLOWED_EVENTS.get(role)
    if events is None:
        # ADMIN: returns all known event types
        return sorted(list(EVENT_TYPE_TO_CATEGORY.keys()) + ["OTHER"])
    return sorted(list(events))


def sanitize_log_for_role(log: ActivityLog, role: str) -> AuditLogResponse:
    """
    Sanitizes activity log records according to RBAC privacy guidelines.
    For FRONT_DESK, suppresses internal details and technical/clinical notes.
    """
    if role == "FRONT_DESK":
        # Front desk sees structural queue events, but not internal algorithmic/clinical details
        return AuditLogResponse(
            id=log.id,
            timestamp=log.timestamp,
            event_type=log.event_type,
            category=log.category,
            description=log.description,
            patient_id=log.patient_id,
            details=None,
            user_id=log.user_id,
            user_name=log.user_name
        )
    return AuditLogResponse(
        id=log.id,
        timestamp=log.timestamp,
        event_type=log.event_type,
        category=log.category,
        description=log.description,
        patient_id=log.patient_id,
        details=log.details,
        user_id=log.user_id,
        user_name=log.user_name
    )


def get_audit_history(
    db: Session,
    current_user: User,
    page: int = 1,
    page_size: int = 20,
    category: Optional[str] = None,
    event_type: Optional[str] = None,
    patient_id: Optional[str] = None,
    user_id: Optional[str] = None,
    start_time: Optional[datetime.datetime] = None,
    end_time: Optional[datetime.datetime] = None,
    search: Optional[str] = None
) -> AuditHistoryResponse:
    """
    Retrieves paginated audit log history with strict role-based and event-level visibility.
    """
    role = current_user.role
    allowed_categories = ROLE_ALLOWED_CATEGORIES.get(role, set())
    allowed_events = ROLE_ALLOWED_EVENTS.get(role)

    # 1. Enforce category authorization
    if category:
        norm_cat = category.strip().upper()
        if norm_cat not in allowed_categories:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: Role '{role}' is not authorized to inspect audit category '{norm_cat}'."
            )
        category_filter = [norm_cat]
    else:
        category_filter = list(allowed_categories)

    # 2. Enforce event-level authorization
    if event_type:
        norm_event = event_type.strip()
        if allowed_events is not None and norm_event not in allowed_events:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Access denied: Role '{role}' is not authorized to inspect audit event type '{norm_event}'."
            )
        event_filter = [norm_event]
    else:
        event_filter = list(allowed_events) if allowed_events is not None else None

    # 3. Construct query
    query = db.query(ActivityLog).filter(ActivityLog.category.in_(category_filter))
    if event_filter is not None:
        query = query.filter(ActivityLog.event_type.in_(event_filter))

    if patient_id:
        query = query.filter(ActivityLog.patient_id == patient_id.strip())
    if user_id:
        query = query.filter(ActivityLog.user_id == user_id.strip())
    if start_time:
        query = query.filter(ActivityLog.timestamp >= start_time)
    if end_time:
        query = query.filter(ActivityLog.timestamp <= end_time)
    if search:
        query = query.filter(ActivityLog.description.ilike(f"%{search.strip()}%"))

    total = query.count()
    total_pages = max(1, math.ceil(total / page_size)) if total > 0 else 1
    offset = (page - 1) * page_size

    logs = query.order_by(ActivityLog.timestamp.desc(), ActivityLog.id.desc()).offset(offset).limit(page_size).all()

    # 4. Role-based payload sanitization
    items = [sanitize_log_for_role(log, role) for log in logs]

    return AuditHistoryResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages
    )
