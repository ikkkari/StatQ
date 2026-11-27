import datetime
from typing import Optional, List
from pydantic import BaseModel


class NotificationResponse(BaseModel):
    id: int
    user_id: str
    title: str
    message: str
    notification_type: str
    category: str
    patient_id: Optional[str] = None
    room_id: Optional[str] = None
    link: Optional[str] = None
    is_read: bool
    is_simulated: bool
    created_at: datetime.datetime
    read_at: Optional[datetime.datetime] = None

    class Config:
        from_attributes = True


class NotificationListResponse(BaseModel):
    items: List[NotificationResponse]
    total: int
    unread_count: int


class UnreadCountResponse(BaseModel):
    unread_count: int


class BulkReadResponse(BaseModel):
    marked_count: int
