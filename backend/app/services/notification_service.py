import asyncio
import datetime
from typing import List, Optional, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import func

from backend.app.models.models import Notification, User
from backend.app.websocket.manager import manager


def create_notification(
    db: Session,
    user_id: str,
    title: str,
    message: str,
    notification_type: str = "INFO",
    category: str = "CLINICAL",
    patient_id: Optional[str] = None,
    room_id: Optional[str] = None,
    link: Optional[str] = None,
    is_simulated: bool = False,
    deduplicate_window_seconds: int = 10,
    commit: bool = True
) -> Notification:
    """
    Creates and persists a notification for user_id.
    Prevents duplicate notifications if an identical event occurred within deduplicate_window_seconds.
    If commit=False, caller must commit the transaction atomically with domain entities.
    """
    now = datetime.datetime.now()

    # Deduplication protection: check if an identical notification was created recently
    if deduplicate_window_seconds > 0:
        cutoff = now - datetime.timedelta(seconds=deduplicate_window_seconds)
        existing = db.query(Notification).filter(
            Notification.user_id == user_id,
            Notification.title == title,
            Notification.patient_id == patient_id,
            Notification.room_id == room_id,
            Notification.created_at >= cutoff
        ).first()
        if existing:
            return existing

    notif = Notification(
        user_id=user_id,
        title=title,
        message=message,
        notification_type=notification_type,
        category=category,
        patient_id=patient_id,
        room_id=room_id,
        link=link,
        is_read=False,
        is_simulated=is_simulated,
        created_at=now
    )
    db.add(notif)
    if commit:
        db.commit()
        db.refresh(notif)
    return notif


def create_role_notifications(
    db: Session,
    roles: List[str],
    title: str,
    message: str,
    notification_type: str = "INFO",
    category: str = "CLINICAL",
    patient_id: Optional[str] = None,
    room_id: Optional[str] = None,
    link: Optional[str] = None,
    is_simulated: bool = False,
    deduplicate_window_seconds: int = 10,
    commit: bool = True
) -> List[Notification]:
    """
    Creates notifications for all active APPROVED users matching specified roles.
    If commit=False, caller must commit the transaction atomically.
    """
    target_users = db.query(User).filter(
        User.role.in_(roles),
        User.status == "APPROVED"
    ).all()

    created: List[Notification] = []
    for user in target_users:
        n = create_notification(
            db=db,
            user_id=user.id,
            title=title,
            message=message,
            notification_type=notification_type,
            category=category,
            patient_id=patient_id,
            room_id=room_id,
            link=link,
            is_simulated=is_simulated,
            deduplicate_window_seconds=deduplicate_window_seconds,
            commit=False
        )
        created.append(n)

    if commit:
        db.commit()
        for n in created:
            db.refresh(n)
    return created


def get_user_notifications(
    db: Session,
    user_id: str,
    unread_only: bool = False,
    category: Optional[str] = None,
    limit: int = 50,
    offset: int = 0
) -> Tuple[List[Notification], int, int]:
    """
    Retrieves paginated notifications strictly owned by user_id.
    Returns (notifications, total_count, unread_count).
    """
    base_query = db.query(Notification).filter(Notification.user_id == user_id)

    # Total unread count for user across categories
    unread_count = db.query(func.count(Notification.id)).filter(
        Notification.user_id == user_id,
        Notification.is_read == False
    ).scalar() or 0

    query = base_query
    if unread_only:
        query = query.filter(Notification.is_read == False)
    if category:
        query = query.filter(Notification.category == category.upper())

    total = query.count()
    items = query.order_by(Notification.created_at.desc(), Notification.id.desc()).offset(offset).limit(limit).all()
    return items, total, unread_count


def get_unread_count(db: Session, user_id: str) -> int:
    """Returns count of unread notifications for a user."""
    return db.query(func.count(Notification.id)).filter(
        Notification.user_id == user_id,
        Notification.is_read == False
    ).scalar() or 0


def mark_notification_as_read(db: Session, notification_id: int, user_id: str) -> Optional[Notification]:
    """
    Marks a single notification as read, enforcing user ownership.
    Returns None if notification does not exist or belongs to another user.
    """
    notif = db.query(Notification).filter(Notification.id == notification_id).first()
    if not notif or notif.user_id != user_id:
        return None

    if not notif.is_read:
        notif.is_read = True
        notif.read_at = datetime.datetime.now()
        db.commit()
        db.refresh(notif)
    return notif


def mark_all_notifications_as_read(db: Session, user_id: str, category: Optional[str] = None) -> int:
    """
    Marks all unread notifications for a user as read.
    Returns the count of updated records.
    """
    query = db.query(Notification).filter(
        Notification.user_id == user_id,
        Notification.is_read == False
    )
    if category:
        query = query.filter(Notification.category == category.upper())

    now = datetime.datetime.now()
    count = query.update({"is_read": True, "read_at": now}, synchronize_session=False)
    db.commit()
    return count


def delete_notification(db: Session, notification_id: int, user_id: str) -> bool:
    """
    Deletes a single notification, enforcing user ownership.
    """
    notif = db.query(Notification).filter(Notification.id == notification_id).first()
    if not notif or notif.user_id != user_id:
        return False
    db.delete(notif)
    db.commit()
    return True


async def async_dispatch_notifications(notifications: List[Notification]):
    """
    Asynchronously delivers notifications to active WebSocket clients.
    """
    for notif in notifications:
        payload = {
            "id": notif.id,
            "user_id": notif.user_id,
            "title": notif.title,
            "message": notif.message,
            "notification_type": notif.notification_type,
            "category": notif.category,
            "patient_id": notif.patient_id,
            "room_id": notif.room_id,
            "link": notif.link,
            "is_read": notif.is_read,
            "is_simulated": notif.is_simulated,
            "created_at": notif.created_at.isoformat() if notif.created_at else None,
        }
        await manager.send_to_user(notif.user_id, "NOTIFICATION_CREATED", payload)


def dispatch_notifications(notifications: List[Notification]):
    """
    Dispatches WebSocket notifications after a database transaction commits.
    If inside a running event loop, schedules as task; otherwise gracefully skips (e.g. sync unit tests).
    """
    if not notifications:
        return
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(async_dispatch_notifications(notifications))
    except RuntimeError:
        pass
