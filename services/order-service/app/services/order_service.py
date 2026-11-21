import json
import logging
import os
import uuid

import httpx
from fastapi import HTTPException, status
from sqlmodel import Session, select

from app.core.logging import request_id_var
from app.models.order import Order
from app.models.outbox import Outbox
from app.schemas.order import OrderCreate
from app.services.outbox_publisher import _get_redis, outbox_publisher

logger = logging.getLogger(__name__)

AUTH_SERVICE_URL: str = os.getenv("AUTH_SERVICE_URL", "http://auth-service:8000")
CATALOG_SERVICE_URL: str = os.getenv("CATALOG_SERVICE_URL", "http://catalog-service:8000")


async def place_order(session: Session, payload: OrderCreate, token: str) -> Order:
    """
    Orchestrates a complete order placement using the Transactional Outbox pattern:
    1. Validate JWT via auth-service
    2. Fetch product + verify stock via catalog-service
    3. Decrement stock in catalog-service
    4. Persist Order entity AND Outbox event in the same DB transaction atomically
    5. Notify background publisher to dispatch the event to Redis Pub/Sub

    Propagates X-Request-ID header across all downstream HTTP calls and Redis Pub/Sub event payloads.
    """
    request_id = request_id_var.get() or f"req-{uuid.uuid4().hex[:12]}"
    headers = {"X-Request-ID": request_id}

    # ── Step 1: JWT validation ────────────────────────────────────────────────
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            auth_resp = await client.post(
                f"{AUTH_SERVICE_URL}/auth/validate",
                json={"token": token},
                headers=headers,
            )
            auth_resp.raise_for_status()
        except httpx.RequestError as exc:
            logger.error("auth-service unreachable: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Authentication service is unavailable.",
            )

        auth_data = auth_resp.json()
        if not auth_data.get("valid"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token is invalid or expired.",
            )
        customer_email: str = auth_data["email"]

    # ── Step 2: Stock check ───────────────────────────────────────────────────
    async with httpx.AsyncClient(timeout=10.0) as client:
        try:
            product_resp = await client.get(
                f"{CATALOG_SERVICE_URL}/products/{payload.product_id}",
                headers=headers,
            )
        except httpx.RequestError as exc:
            logger.error("catalog-service unreachable: %s", exc)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Catalog service is unavailable.",
            )

        if product_resp.status_code == 404:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product {payload.product_id} not found.",
            )
        product_resp.raise_for_status()
        product = product_resp.json()

        if product["stock"] < payload.quantity:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Insufficient stock. "
                    f"Available: {product['stock']}, requested: {payload.quantity}."
                ),
            )
        total_price: float = round(product["price"] * payload.quantity, 2)

    # ── Step 3: Decrement stock ───────────────────────────────────────────────
    async with httpx.AsyncClient(timeout=10.0) as client:
        stock_resp = await client.patch(
            f"{CATALOG_SERVICE_URL}/products/{payload.product_id}/stock",
            json={"quantity": -payload.quantity},
            headers=headers,
        )
        stock_resp.raise_for_status()

    # ── Step 4: Persist Order & Outbox event atomically ───────────────────────
    order = Order(
        product_id=payload.product_id,
        quantity=payload.quantity,
        customer_email=customer_email,
        total_price=total_price,
        status="confirmed",
    )
    session.add(order)
    session.flush()  # Populates order.id before commit

    event = {
        "request_id": request_id,
        "order_id": order.id,
        "customer_email": customer_email,
        "product_id": payload.product_id,
        "quantity": payload.quantity,
        "total_price": total_price,
        "product_name": product.get("name", ""),
    }

    outbox_entry = Outbox(
        event_type="order.created",
        payload=json.dumps(event),
        status="pending",
    )
    session.add(outbox_entry)
    session.commit()
    session.refresh(order)

    # ── Step 5: Notify background publisher ───────────────────────────────────
    outbox_publisher.notify()

    return order


def get_order(session: Session, order_id: int) -> Order:
    order = session.get(Order, order_id)
    if not order:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Order {order_id} not found.",
        )
    return order


def list_orders(session: Session):
    return list(session.exec(select(Order)).all())
