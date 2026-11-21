import os
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool

# Ensure background outbox publisher does not auto-run against external Redis during unit test suite
os.environ["DISABLE_OUTBOX_PUBLISHER"] = "true"

from app.db.session import get_session
from app.main import app


@pytest.fixture(name="session")
def session_fixture():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    SQLModel.metadata.drop_all(engine)


@pytest.fixture(name="client")
def client_fixture(session: Session):
    def get_session_override():
        yield session

    app.dependency_overrides[get_session] = get_session_override
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


# ── Shared valid token (signed locally — tests do not call real auth-service) ──
VALID_TOKEN = "test.valid.token"
CUSTOMER_EMAIL = "customer@example.com"
