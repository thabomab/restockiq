import base64
import hashlib
import hmac
import json
from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import app.main as main_module
from app.config import settings
from app.db import get_session
from app.main import app
from app.models import DailySales, StockMovement, UnmappedPosEvent
from app.pos.yoco import YocoAdapter


def _signature(body: bytes, secret: str) -> str:
    return base64.b64encode(
        hmac.new(secret.encode(), body, hashlib.sha1).digest()
    ).decode()


def _loyverse_body(
    event_id: str = "receipt-1",
    item_id: str = "pos-muffin",
    quantity: int = 2,
    event_type: str = "SALE",
    occurred_at: datetime | None = None,
) -> bytes:
    payload = {
        "type": "receipts.update",
        "receipts": [
            {
                "id": event_id,
                "receipt_type": event_type,
                "receipt_date": (occurred_at or datetime.now(UTC)).isoformat(),
                "line_items": [
                    {
                        "item_id": item_id,
                        "item_name": "Chocolate Muffin",
                        "quantity": quantity,
                    }
                ],
            }
        ],
    }
    return json.dumps(payload, separators=(",", ":")).encode()


def _signed_post(
    client: TestClient, body: bytes, signature: str | None = None
):
    headers = {"Content-Type": "application/json"}
    if signature is not None:
        headers["X-Loyverse-Signature"] = signature
    return client.post("/webhooks/pos/loyverse", content=body, headers=headers)


def _create_item_and_mapping(client: TestClient, stock: int = 20) -> None:
    item = client.post(
        "/items",
        json={
            "sku": "MUFFIN",
            "name": "Chocolate Muffin",
            "opening_stock": stock,
            "lead_time_days": 2,
            "target_cover_days": 4,
        },
    )
    assert item.status_code == 201
    mapping = client.post(
        "/pos/mappings",
        json={
            "provider": "loyverse",
            "external_item_id": "pos-muffin",
            "external_item_name": "Chocolate Muffin",
            "sku": "MUFFIN",
            "unit_multiplier": 1,
        },
    )
    assert mapping.status_code == 201


def _session_rows(model):
    session_generator = app.dependency_overrides[get_session]()
    session = next(session_generator)
    try:
        return list(session.scalars(select(model)))
    finally:
        session_generator.close()


def test_loyverse_valid_signature_updates_stock_and_daily_sales(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "test-secret")
    _create_item_and_mapping(client)
    event_date = date(2025, 3, 8)
    body = _loyverse_body(
        occurred_at=datetime(2025, 3, 8, 10, tzinfo=UTC)
    )

    response = _signed_post(client, body, _signature(body, "test-secret"))

    assert response.status_code == 200
    assert response.json()["processed"] == 1
    assert client.get("/items/MUFFIN").json()["on_hand"] == 18
    sales = _session_rows(DailySales)
    assert [(row.sales_date, row.sold_units) for row in sales] == [(event_date, 2)]


@pytest.mark.parametrize(
    ("signature", "expected_status"),
    [("bad", 401), (None, 401)],
)
def test_loyverse_invalid_or_missing_signature_is_rejected(
    client: TestClient, monkeypatch, signature: str | None, expected_status: int
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "test-secret")
    body = _loyverse_body()

    response = _signed_post(client, body, signature)

    assert response.status_code == expected_status


def test_unconfigured_loyverse_secret_returns_503(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "")

    response = _signed_post(client, _loyverse_body())

    assert response.status_code == 503


def test_duplicate_retry_changes_stock_and_daily_sales_only_once(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "test-secret")
    _create_item_and_mapping(client)
    body = _loyverse_body(event_id="duplicate-sale")
    signature = _signature(body, "test-secret")

    first = _signed_post(client, body, signature)
    replay = _signed_post(client, body, signature)

    assert first.json()["processed"] == 1
    assert replay.json()["duplicates"] == 1
    assert client.get("/items/MUFFIN").json()["on_hand"] == 18
    assert sum(row.sold_units for row in _session_rows(DailySales)) == 2
    assert len(_session_rows(StockMovement)) == 1


def test_mapping_unit_multiplier_applies_to_stock_and_daily_sales(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "test-secret")
    _create_item_and_mapping(client)
    client.post(
        "/pos/mappings",
        json={
            "provider": "loyverse",
            "external_item_id": "pos-muffin",
            "sku": "MUFFIN",
            "unit_multiplier": 3,
        },
    )
    body = _loyverse_body(event_id="pack-sale", quantity=2)

    response = _signed_post(client, body, _signature(body, "test-secret"))

    assert response.status_code == 200
    assert client.get("/items/MUFFIN").json()["on_hand"] == 14
    assert _session_rows(DailySales)[0].sold_units == 6


def test_refund_restores_stock_without_deleting_original_sale(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "test-secret")
    _create_item_and_mapping(client)
    sale_date = datetime(2025, 5, 15, tzinfo=UTC)
    sale = _loyverse_body("original-sale", quantity=3, occurred_at=sale_date)
    refund = _loyverse_body(
        "refund-1", quantity=1, event_type="REFUND", occurred_at=sale_date
    )

    assert _signed_post(client, sale, _signature(sale, "test-secret")).status_code == 200
    refund_response = _signed_post(
        client, refund, _signature(refund, "test-secret")
    )

    assert refund_response.json()["processed"] == 1
    assert client.get("/items/MUFFIN").json()["on_hand"] == 18
    movements = _session_rows(StockMovement)
    assert sorted(movement.delta for movement in movements) == [-3, 1]
    assert [(row.sales_date, row.sold_units) for row in _session_rows(DailySales)] == [
        (sale_date.date(), 2)
    ]


def test_refund_daily_sales_are_floored_at_zero(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "test-secret")
    _create_item_and_mapping(client)
    occurred_at = datetime(2025, 5, 15, tzinfo=UTC)
    sale = _loyverse_body("small-sale", quantity=1, occurred_at=occurred_at)
    refund = _loyverse_body(
        "larger-refund", quantity=3, event_type="REFUND", occurred_at=occurred_at
    )

    _signed_post(client, sale, _signature(sale, "test-secret"))
    response = _signed_post(client, refund, _signature(refund, "test-secret"))

    assert response.status_code == 200
    assert client.get("/items/MUFFIN").json()["on_hand"] == 22
    assert _session_rows(DailySales)[0].sold_units == 0


def test_historical_event_uses_receipt_utc_date_not_receive_date(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "test-secret")
    _create_item_and_mapping(client)
    occurred_at = datetime.now(UTC) - timedelta(days=30)
    body = _loyverse_body(occurred_at=occurred_at)

    response = _signed_post(client, body, _signature(body, "test-secret"))

    assert response.status_code == 200
    assert _session_rows(DailySales)[0].sales_date == occurred_at.date()


def test_unmapped_event_is_quarantined_once_and_can_be_resolved(
    client: TestClient, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "test-secret")
    client.post(
        "/items",
        json={"sku": "NEW-ITEM", "name": "New Item", "opening_stock": 5},
    )
    body = _loyverse_body(item_id="new-pos-item", event_id="unmapped-event")
    signature = _signature(body, "test-secret")

    first = _signed_post(client, body, signature)
    retry = _signed_post(client, body, signature)

    assert first.status_code == retry.status_code == 200
    assert first.json()["unmapped"] == retry.json()["unmapped"] == 1
    rows = _session_rows(UnmappedPosEvent)
    assert len(rows) == 1
    resolved = client.post(
        f"/pos/unmapped/{rows[0].id}/resolve",
        json={"sku": "NEW-ITEM", "create_mapping": True},
    )

    assert resolved.status_code == 200
    assert resolved.json()["status"] == "RESOLVED"
    assert client.get("/items/NEW-ITEM").json()["on_hand"] == 3
    assert len(_session_rows(StockMovement)) == 1


def test_negative_stock_is_quarantined_and_acknowledged(
    client: TestClient, monkeypatch, caplog
) -> None:
    monkeypatch.setattr(settings, "pos_webhook_secret_loyverse", "test-secret")
    _create_item_and_mapping(client, stock=1)
    body = _loyverse_body(event_id="oversold", quantity=2)

    response = _signed_post(client, body, _signature(body, "test-secret"))

    assert response.status_code == 200
    assert response.json()["discrepancies"] == 1
    assert "STOCK_DISCREPANCY" in caplog.text
    rows = _session_rows(UnmappedPosEvent)
    assert len(rows) == 1
    assert rows[0].status == "STOCK_DISCREPANCY"
    assert client.get("/items/MUFFIN").json()["on_hand"] == 1


class FakeOrderFetcher:
    def __init__(self) -> None:
        self.requested_order_id: str | None = None

    def fetch_order(self, order_id: str) -> dict:
        self.requested_order_id = order_id
        return {
            "createdAt": "2025-06-01T10:00:00Z",
            "line_items": [{"item_id": "yoco-muffin", "name": "Muffin", "quantity": 1}],
        }


def _yoco_signature(body: bytes, secret: bytes, webhook_id: str, timestamp: str) -> str:
    content = f"{webhook_id}.{timestamp}.{body.decode()}".encode()
    digest = hmac.new(secret, content, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode()


def test_yoco_standard_webhook_signature_and_order_fetcher(
    client: TestClient, monkeypatch
) -> None:
    fetcher = FakeOrderFetcher()
    adapter = YocoAdapter(fetcher, clock=lambda: 1_750_000_000)
    monkeypatch.setattr(
        main_module, "_get_pos_adapter", lambda provider: (adapter, "test-secret")
    )
    client.post(
        "/items",
        json={"sku": "YOCO", "name": "Muffin", "opening_stock": 4},
    )
    client.post(
        "/pos/mappings",
        json={
            "provider": "yoco",
            "external_item_id": "yoco-muffin",
            "sku": "YOCO",
        },
    )
    body = b'{"id":"order-42","type":"order.paid"}'
    timestamp = "1750000000"
    headers = {
        "webhook-id": "webhook-42",
        "webhook-timestamp": timestamp,
        "webhook-signature": _yoco_signature(body, b"test-secret", "webhook-42", timestamp),
    }

    response = client.post("/webhooks/pos/yoco", content=body, headers=headers)

    assert response.status_code == 200
    assert response.json()["processed"] == 1
    assert fetcher.requested_order_id == "order-42"
    assert client.get("/items/YOCO").json()["on_hand"] == 3


@pytest.mark.parametrize("invalid_kind", ["expired", "bad_signature"])
def test_yoco_expired_or_invalid_signature_is_rejected(
    client: TestClient, monkeypatch, invalid_kind: str
) -> None:
    adapter = YocoAdapter(FakeOrderFetcher(), clock=lambda: 1_750_000_000)
    monkeypatch.setattr(
        main_module, "_get_pos_adapter", lambda provider: (adapter, "test-secret")
    )
    body = b'{"id":"order-42"}'
    timestamp = "1749999000" if invalid_kind == "expired" else "1750000000"
    signature = (
        "v1,bad"
        if invalid_kind == "bad_signature"
        else _yoco_signature(body, b"test-secret", "webhook-42", timestamp)
    )
    headers = {
        "webhook-id": "webhook-42",
        "webhook-timestamp": timestamp,
        "webhook-signature": signature,
    }

    response = client.post("/webhooks/pos/yoco", content=body, headers=headers)

    assert response.status_code == 401
