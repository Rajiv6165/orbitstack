"""
Tests for Transactional Outbox Pattern in order-service.

Simulates:
1. Writing order and outbox event in the same DB transaction
2. Redis down: order is persisted, outbox event is saved as 'pending' with failure logged & backoff scheduled
3. Redis recovering: outbox publisher retries, successfully publishes to Redis, and marks event 'published'
4. Eventual delivery to notification subscriber
"""
from datetime import datetime, timedelta
import json
from unittest.mock import MagicMock, patch
import pytest
import redis
from sqlmodel import select

from app.models.order import Order
from app.models.outbox import Outbox
from app.schemas.order import OrderCreate
from app.services.order_service import place_order
from app.services.outbox_publisher import OutboxPublisher
from tests.conftest import CUSTOMER_EMAIL, VALID_TOKEN
from tests.test_orders import _make_async_client, _auth_ok_response, _product_ok_response, _stock_adjust_response


class TestTransactionalOutbox:
    @pytest.mark.asyncio
    async def test_order_creation_persists_outbox_atomically(self, session):
        """Placing an order must atomically persist both the Order and Outbox event."""
        payload = OrderCreate(product_id=1, quantity=2)

        with patch(
            "app.services.order_service.httpx.AsyncClient",
            side_effect=[
                _make_async_client(_auth_ok_response()),
                _make_async_client(_product_ok_response(price=15.0)),
                _make_async_client(_stock_adjust_response()),
            ],
        ):
            order = await place_order(session=session, payload=payload, token=VALID_TOKEN)

        assert order.id is not None
        assert order.status == "confirmed"

        # Verify Outbox row exists in the same session
        outbox_items = list(session.exec(select(Outbox)).all())
        assert len(outbox_items) == 1
        item = outbox_items[0]

        assert item.event_type == "order.created"
        assert item.status == "pending"
        assert item.retry_count == 0
        assert item.published_at is None
        assert item.next_retry_at is None

        # Verify payload contents
        event_data = json.loads(item.payload)
        assert event_data["order_id"] == order.id
        assert event_data["customer_email"] == CUSTOMER_EMAIL
        assert event_data["product_id"] == 1
        assert event_data["quantity"] == 2
        assert event_data["total_price"] == 30.0
        assert "request_id" in event_data

    @pytest.mark.asyncio
    async def test_redis_down_then_recovering_delivers_notification(self, session):
        """
        Simulate:
        1. Order is saved while Redis is down (ConnectionError).
        2. Order succeeds, outbox row records error and schedules exponential backoff.
        3. Redis recovers, publisher retries, marks row 'published', and notification is delivered.
        """
        payload = OrderCreate(product_id=1, quantity=1)

        with patch(
            "app.services.order_service.httpx.AsyncClient",
            side_effect=[
                _make_async_client(_auth_ok_response()),
                _make_async_client(_product_ok_response(price=25.0)),
                _make_async_client(_stock_adjust_response()),
            ],
        ):
            order = await place_order(session=session, payload=payload, token=VALID_TOKEN)

        publisher = OutboxPublisher(engine=session.bind)

        # ── Step 1: Redis is DOWN ─────────────────────────────────────────────
        mock_down_redis = MagicMock()
        mock_down_redis.publish.side_effect = redis.ConnectionError("Could not connect to Redis at redis:6379")

        with pytest.raises(redis.ConnectionError):
            publisher.process_outbox_batch(session=session, redis_client=mock_down_redis)

        # Verify state after Redis down: row is still pending, retry count incremented
        outbox_item = session.exec(select(Outbox).where(Outbox.id == 1)).first()
        assert outbox_item is not None
        assert outbox_item.status == "pending"
        assert outbox_item.retry_count == 1
        assert "Could not connect to Redis" in outbox_item.last_error
        assert outbox_item.published_at is None
        assert outbox_item.next_retry_at is not None
        assert outbox_item.next_retry_at > datetime.utcnow()

        # ── Step 2: Attempting retry before backoff window expires should skip ──
        mock_recovered_redis = MagicMock()
        published_count = publisher.process_outbox_batch(session=session, redis_client=mock_recovered_redis)
        assert published_count == 0  # Skipped because next_retry_at is in the future
        mock_recovered_redis.publish.assert_not_called()

        # ── Step 3: Redis RECOVERS and backoff window elapses ─────────────────
        # Simulate backoff window elapsed
        outbox_item.next_retry_at = datetime.utcnow() - timedelta(seconds=1)
        session.add(outbox_item)
        session.commit()

        delivered_messages = []
        def mock_publish(channel, message):
            delivered_messages.append({"channel": channel, "message": json.loads(message)})
            return 1

        mock_recovered_redis.publish.side_effect = mock_publish

        published_count = publisher.process_outbox_batch(session=session, redis_client=mock_recovered_redis)
        assert published_count == 1

        # Verify state after recovery
        session.refresh(outbox_item)
        assert outbox_item.status == "published"
        assert outbox_item.published_at is not None
        assert outbox_item.last_error is None

        # Verify message was delivered to Redis on 'order.created' channel
        assert len(delivered_messages) == 1
        msg = delivered_messages[0]
        assert msg["channel"] == "order.created"
        assert msg["message"]["order_id"] == order.id
        assert msg["message"]["customer_email"] == CUSTOMER_EMAIL
        assert msg["message"]["total_price"] == 25.0

    def test_exponential_backoff_calculation(self, session):
        """Verify backoff intervals grow exponentially with retry count."""
        publisher = OutboxPublisher(max_backoff=60.0)

        item = Outbox(
            event_type="order.created",
            payload=json.dumps({"test": "data"}),
            status="pending",
        )
        session.add(item)
        session.commit()
        session.refresh(item)

        mock_redis = MagicMock()
        mock_redis.publish.side_effect = redis.TimeoutError("Redis timed out")

        # Retry 1: 2^(1-1) = 1s backoff
        before = datetime.utcnow()
        with pytest.raises(redis.TimeoutError):
            publisher.process_outbox_batch(session=session, redis_client=mock_redis)
        session.refresh(item)
        assert item.retry_count == 1
        expected_min = before + timedelta(seconds=0.5)
        expected_max = before + timedelta(seconds=1.5)
        assert expected_min <= item.next_retry_at <= expected_max

        # Retry 2: 2^(2-1) = 2s backoff
        item.next_retry_at = datetime.utcnow() - timedelta(seconds=1)
        session.add(item)
        session.commit()

        before = datetime.utcnow()
        with pytest.raises(redis.TimeoutError):
            publisher.process_outbox_batch(session=session, redis_client=mock_redis)
        session.refresh(item)
        assert item.retry_count == 2
        assert before + timedelta(seconds=1.5) <= item.next_retry_at <= before + timedelta(seconds=2.5)

        # Retry 3: 2^(3-1) = 4s backoff
        item.next_retry_at = datetime.utcnow() - timedelta(seconds=1)
        session.add(item)
        session.commit()

        before = datetime.utcnow()
        with pytest.raises(redis.TimeoutError):
            publisher.process_outbox_batch(session=session, redis_client=mock_redis)
        session.refresh(item)
        assert item.retry_count == 3
        assert before + timedelta(seconds=3.5) <= item.next_retry_at <= before + timedelta(seconds=4.5)
