from datetime import datetime
from typing import Optional

from sqlmodel import Column, Field, SQLModel, Text


class Outbox(SQLModel, table=True):
    """
    Transactional outbox table for reliable event delivery.
    Events are committed in the same database transaction as business entities.
    """

    __tablename__ = "outbox"

    id: Optional[int] = Field(default=None, primary_key=True)
    event_type: str = Field(default="order.created", index=True)
    payload: str = Field(sa_column=Column(Text, nullable=False))
    status: str = Field(default="pending", index=True)  # pending, published, failed
    retry_count: int = Field(default=0)
    last_error: Optional[str] = Field(default=None, sa_column=Column(Text, nullable=True))
    created_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    published_at: Optional[datetime] = Field(default=None)
    next_retry_at: Optional[datetime] = Field(default=None)
