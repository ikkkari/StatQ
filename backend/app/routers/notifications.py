from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from backend.app.database import get_db
from backend.app.models.models import User
from backend.app.schemas.notification import (
    NotificationResponse,
    NotificationListResponse,
    UnreadCountResponse,
    BulkReadResponse,
)
from backend.app.services.notification_service import (
    get_user_notifications,
    get_unread_count,
    mark_notification_as_read,
    mark_all_notifications_as_read,
    delete_notification,
)
from backend.app.dependencies.auth import get_current_approved_user, verify_csrf_token

router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


@router.get("", response_model=NotificationListResponse)
def list_notifications(
    unread_only: bool = Query(False, description="Filter only unread notifications"),
    category: Optional[str] = Query(None, description="Filter by category (CLINICAL, QUEUE, ROOMS, SIMULATION, SECURITY, ADMIN, OTHER)"),
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_approved_user)
):
    """
    Lists paginated notifications strictly owned by the authenticated user.
    Enforces user isolation so clinical staff never inspect other users' private notifications.
    """
    items, total, unread_count = get_user_notifications(
        db=db,
        user_id=current_user.id,
        unread_only=unread_only,
        category=category,
        limit=limit,
        offset=offset
    )
    return NotificationListResponse(
        items=items,
        total=total,
        unread_count=unread_count
    )


@router.get("/unread-count", response_model=UnreadCountResponse)
def unread_count_endpoint(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_approved_user)
):
    """
    Returns the count of unread notifications for the active user badge.
    """
    count = get_unread_count(db=db, user_id=current_user.id)
    return UnreadCountResponse(unread_count=count)


@router.patch("/{notification_id}/read", response_model=NotificationResponse)
def mark_read(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_approved_user),
    _: None = Depends(verify_csrf_token)
):
    """
    Marks a single notification as read.
    Enforces ownership check: returns 404 if notification belongs to another user.
    """
    notif = mark_notification_as_read(db=db, notification_id=notification_id, user_id=current_user.id)
    if not notif:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Notification {notification_id} not found."
        )
    return notif


@router.post("/mark-all-read", response_model=BulkReadResponse)
def mark_all_read(
    category: Optional[str] = Query(None, description="Optional category filter to mark read"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_approved_user),
    _: None = Depends(verify_csrf_token)
):
    """
    Marks all unread notifications for the current user as read in bulk.
    """
    count = mark_all_notifications_as_read(db=db, user_id=current_user.id, category=category)
    return BulkReadResponse(marked_count=count)


@router.delete("/{notification_id}")
def delete_notification_endpoint(
    notification_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_approved_user),
    _: None = Depends(verify_csrf_token)
):
    """
    Deletes an individual notification belonging to the active user.
    """
    success = delete_notification(db=db, notification_id=notification_id, user_id=current_user.id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Notification {notification_id} not found."
        )
    return {"message": "Notification deleted successfully."}
