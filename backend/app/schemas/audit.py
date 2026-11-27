import datetime
from typing import Optional, List
from pydantic import BaseModel


class AuditLogResponse(BaseModel):
    id: int
    timestamp: datetime.datetime
    event_type: str
    category: str
    description: str
    patient_id: Optional[str] = None
    details: Optional[str] = None
    user_id: Optional[str] = None
    user_name: Optional[str] = None

    class Config:
        from_attributes = True


class AuditHistoryResponse(BaseModel):
    items: List[AuditLogResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
