from datetime import UTC, datetime, timedelta, timezone

import pytest
from fastapi import FastAPI, Query, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel

from gatehouse.api.errors import APIError, register_error_handlers
from gatehouse.api.input import StrictRequest, parse_json
from gatehouse.api.serialization import json_response, utc_iso
from gatehouse.main import create_app


class Example(StrictRequest):
    quantity: int


@pytest.fixture
def client():
    app = FastAPI()
    register_error_handlers(app)

    @app.post("/test")
    async def example(request: Request):
        state = request.headers.get("x-test-stage")
        if state == "anonymous":
            raise APIError("unauthenticated", "Authentication is required.")
        if state == "other-tenant":
            raise APIError("not_found", "Resource not found.")
        if state == "disallowed":
            raise APIError("forbidden", "This action is forbidden.")
        payload = await parse_json(request, Example, max_bytes=64)
        if payload.quantity == 0:
            raise APIError("sold_out", "No inventory remains.")
        return json_response(payload)

    @app.get("/typed-query")
    async def typed_query(count: int = Query()):
        return {"count": count}

    @app.get("/unexpected")
    async def unexpected():
        raise RuntimeError("diagnostic details")

    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def assert_error(response, status, code):
    assert response.status_code == status
    value = response.json()
    assert value == {"error": {"code": code, "message": value["error"]["message"]}}
    assert str(value["error"]["message"]).strip()


@pytest.mark.parametrize(
    "body",
    [
        b'{"quantity":',
        b'{"quantity": "1"}',
        b'{"quantity": true}',
        b'{"quantity": 1.0}',
        b'{"quantity": 1, "extra": 2}',
        b'{"quantity": 1, "quantity": 2}',
        b'{"quantity": Infinity}',
        b'{"quantity": 1e999}',
        b'{"quantity": "\\ud800"}',
        b'{"quantity": "\\u0000"}',
        b'{"quantity": "\xff"}',
        b'[1]',
        b'{}',
    ],
)
def test_invalid_input_is_400(client, body):
    response = client.post("/test", content=body, headers={"content-type": "application/json"})
    assert_error(response, 400, "validation_error")


@pytest.mark.parametrize(
    ("stage", "status", "code"),
    [
        ("anonymous", 401, "unauthenticated"),
        ("other-tenant", 404, "not_found"),
        ("disallowed", 403, "forbidden"),
    ],
)
def test_gates_precede_body_validation(client, stage, status, code):
    response = client.post(
        "/test", content=b"x" * 65, headers={"x-test-stage": stage, "content-type": "application/json"}
    )
    assert_error(response, status, code)


def test_media_size_and_conflict(client):
    assert_error(client.post("/test", content=b"{}"), 400, "unsupported_media_type")

    def chunks():
        yield b" " * 40
        yield b" " * 25

    oversize = client.post("/test", content=chunks(), headers={"content-type": "application/json"})
    assert_error(oversize, 413, "payload_too_large")
    assert_error(client.post("/test", json={"quantity": 0}), 409, "sold_out")
    assert client.post("/test", json={"quantity": 1}).json() == {"quantity": 1}


def test_framework_validation_and_sanitized_exception(client):
    assert_error(client.get("/typed-query?count=NaN"), 400, "validation_error")
    response = client.get("/unexpected")
    assert_error(response, 500, "internal_error")
    assert "diagnostic details" not in response.text


def test_production_router_only_exposes_health():
    client = TestClient(create_app())
    for path in ("/", "/docs", "/openapi.json", "/api/health/", "/api/orders"):
        assert_error(client.get(path), 404, "not_found")
    assert_error(client.post("/api/health"), 404, "not_found")


def test_utc_serialization_handles_nested_models_and_dicts():
    class Record(BaseModel):
        created_at: datetime

    local = datetime(2026, 12, 5, 9, 30, 0, 123400, tzinfo=timezone(timedelta(hours=-5)))
    expected = "2026-12-05T14:30:00.123400Z"
    assert utc_iso(local) == expected
    assert utc_iso(datetime(2026, 12, 5, tzinfo=UTC)) == "2026-12-05T00:00:00Z"
    assert json_response({"rows": [Record(created_at=local), {"created_at": local}]}).body == (
        b'{"rows":[{"created_at":"2026-12-05T14:30:00.123400Z"},{"created_at":"2026-12-05T14:30:00.123400Z"}]}'
    )
    with pytest.raises(ValueError):
        utc_iso(local.replace(tzinfo=None))
