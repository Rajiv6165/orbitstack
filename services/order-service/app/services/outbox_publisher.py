import asyncio
from datetime import datetime, timedelta
import json
import logging
import os
from typing import Optional

import redis
from sqlmodel import Session, or_, select

from app.db.session import engine as default_engine
from app.models.outbox import Outbox

logger = logging.getLogger(__name__)

REDIS_URL: str = os.getenv("REDIS_URL", "redis://redis:6379")


def _get_redis(url: Optional[str] = None) -> redis.Redis:
    target_url = url or REDIS_URL
    return redis.from_url(target_url, decode_responses=True)


class OutboxPublisher:
    """
    Background publisher implementing the Transactional Outbox pattern.
    Reads pending events from the `outbox` table, publishes them to Redis Pub/Sub,
    and updates their status to 'published' with a timestamp.

    Includes exponential retry and backoff when Redis is unavailable.
    """

    def __init__(
        self,
        engine=None,
        redis_client: Optional[redis.Redis] = None,
        poll_interval: float = 1.0,
        max_backoff: float = 60.0,
    ):
        self.engine = engine or default_engine
        self.redis_client = redis_client
        self.poll_interval = poll_interval
        self.max_backoff = max_backoff
        self._running = False
        self._notify_event: Optional[asyncio.Event] = None

    def _ensure_notify_event(self) -> asyncio.Event:
        if self._notify_event is None:
            self._notify_event = asyncio.Event()
        return self._notify_event

    def notify(self) -> None:
        """Signals the background publisher that new outbox entries are available."""
        if self._notify_event is not None:
            self._notify_event.set()

    def process_outbox_batch(
        self,
        session: Optional[Session] = None,
        batch_size: int = 50,
        redis_client: Optional[redis.Redis] = None,
    ) -> int:
        """
        Processes a batch of pending outbox messages.
        Returns the number of messages successfully published.
        """
        if session is not None:
            return self._process_batch_with_session(session, batch_size, redis_client)

        with Session(self.engine) as new_session:
            return self._process_batch_with_session(new_session, batch_size, redis_client)

    def _process_batch_with_session(
        self,
        session: Session,
        batch_size: int,
        redis_client: Optional[redis.Redis] = None,
    ) -> int:
        now = datetime.utcnow()
        statement = (
            select(Outbox)
            .where(
                Outbox.status == "pending",
                or_(Outbox.next_retry_at == None, Outbox.next_retry_at <= now),  # noqa: E711
            )
            .order_by(Outbox.created_at.asc())
            .limit(batch_size)
        )
        items = list(session.exec(statement).all())
        if not items:
            return 0

        r = redis_client or self.redis_client or _get_redis()
        published_count = 0

        for item in items:
            try:
                r.publish(item.event_type, item.payload)
                item.status = "published"
                item.published_at = datetime.utcnow()
                item.last_error = None
                session.add(item)
                session.commit()
                published_count += 1
                logger.info(
                    "Published outbox event #%s (%s)",
                    item.id,
                    item.event_type,
                )
            except Exception as exc:
                item.retry_count += 1
                item.last_error = str(exc)
                # Exponential backoff: 2^(retry_count - 1), capped at max_backoff
                backoff_seconds = min(2 ** (item.retry_count - 1), self.max_backoff)
                item.next_retry_at = datetime.utcnow() + timedelta(seconds=backoff_seconds)
                session.add(item)
                session.commit()
                logger.warning(
                    "Failed to publish outbox event #%s (attempt %d, next retry in %ds): %s",
                    item.id,
                    item.retry_count,
                    backoff_seconds,
                    exc,
                )
                # If Redis connection itself fails, re-raise to activate loop backoff
                if isinstance(exc, (redis.RedisError, ConnectionError, OSError)):
                    raise

        return published_count

    async def run_loop(self) -> None:
        """Continuous background task loop with polling and event-driven wakeups."""
        self._running = True
        event = self._ensure_notify_event()
        current_backoff = self.poll_interval

        logger.info("Outbox publisher background task started.")
        while self._running:
            try:
                published = await asyncio.to_thread(self.process_outbox_batch)
                if published > 0:
                    current_backoff = self.poll_interval
            except Exception as exc:
                logger.warning(
                    "Outbox publisher encountered error: %s — backing off for %.1fs",
                    exc,
                    current_backoff,
                )
                current_backoff = min(current_backoff * 2, self.max_backoff)

            try:
                await asyncio.wait_for(event.wait(), timeout=current_backoff)
                event.clear()
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                break

        logger.info("Outbox publisher background task stopped.")

    def stop(self) -> None:
        """Stops the background task."""
        self._running = False
        if self._notify_event is not None:
            self._notify_event.set()


outbox_publisher = OutboxPublisher()
