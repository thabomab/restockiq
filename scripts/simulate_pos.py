#!/usr/bin/env python3
"""Send signed sample Loyverse receipts to a running local RestockIQ API."""

import base64
import hashlib
import hmac
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

BASE_URL = "http://127.0.0.1:8000"
SECRET_NAME = "POS_WEBHOOK_SECRET_LOYVERSE"
ITEMS = (
    ("CAFE-MUFFIN", "Chocolate Muffin", "loyverse-muffin", 30),
    ("CAFE-CROISSANT", "Croissant", "loyverse-croissant", 5),
    ("CAFE-COLDBREW", "Cold Brew Bottle", "loyverse-coldbrew", 3),
)


def _secret() -> str:
    secret = os.environ.get(SECRET_NAME)
    if secret:
        return secret
    env_path = Path(".env")
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip() == SECRET_NAME:
                secret = value.strip().strip("\"'")
                if secret:
                    return secret
    raise SystemExit(f"Set {SECRET_NAME} in the environment or .env before running.")


def _signed_headers(body: bytes, secret: str) -> dict[str, str]:
    digest = hmac.new(secret.encode(), body, hashlib.sha1).digest()
    signature = base64.b64encode(digest).decode()
    return {"Content-Type": "application/json", "X-Loyverse-Signature": signature}


def _receipt(
    event_id: str,
    occurred_at: datetime,
    items: list[tuple[str, str, int]],
    receipt_type: str = "SALE",
) -> bytes:
    return json.dumps(
        {
            "type": "receipts.update",
            "receipts": [
                {
                    "id": event_id,
                    "receipt_type": receipt_type,
                    "receipt_date": occurred_at.isoformat(),
                    "line_items": [
                        {"item_id": item_id, "item_name": name, "quantity": quantity}
                        for item_id, name, quantity in items
                    ],
                }
            ],
        },
        separators=(",", ":"),
    ).encode()


def _ensure_items(client: httpx.Client, batch_id: str) -> None:
    for sku, name, external_id, _ in ITEMS:
        response = client.get(f"/items/{sku}")
        if response.status_code == 404:
            response = client.post(
                "/items",
                json={
                    "sku": sku,
                    "name": name,
                    "opening_stock": 0,
                    "lead_time_days": 2,
                    "target_cover_days": 5,
                },
            )
        response.raise_for_status()

        mapping = client.post(
            "/pos/mappings",
            json={
                "provider": "loyverse",
                "external_item_id": external_id,
                "external_item_name": name,
                "sku": sku,
                "unit_multiplier": 1,
            },
        )
        mapping.raise_for_status()
        movement = client.post(
            f"/items/{sku}/movements",
            headers={"Idempotency-Key": f"pos-simulator-opening-{batch_id}-{sku}"},
            json={"delta": 1000, "reason": "POS simulator opening restock"},
        )
        movement.raise_for_status()


def _post_receipt(client: httpx.Client, body: bytes, secret: str) -> httpx.Response:
    return client.post(
        "/webhooks/pos/loyverse",
        content=body,
        headers=_signed_headers(body, secret),
    )


def main() -> None:
    secret = _secret()
    batch_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    results: dict[str, object] = {}

    with httpx.Client(base_url=BASE_URL, timeout=10.0) as client:
        _ensure_items(client, batch_id)
        today = datetime.now(UTC)
        for offset in range(21, 0, -1):
            sale_day = (today - timedelta(days=offset)).date()
            quantities = (
                (7, 10, 6)
                if sale_day.weekday() == 5
                else (1, 2, 1)
                if sale_day.weekday() == 1
                else (3, 4, 2)
            )
            body = _receipt(
                f"sim-{batch_id}-{sale_day.isoformat()}",
                datetime.combine(sale_day, datetime.min.time(), UTC).replace(hour=10),
                [
                    (ITEMS[index][2], ITEMS[index][1], quantities[index])
                    for index in range(len(ITEMS))
                ],
            )
            response = _post_receipt(client, body, secret)
            response.raise_for_status()
        results["21_days"] = "signed receipts ingested (Saturday rushes, quiet Tuesdays)"

        duplicate_body = _receipt(
            f"sim-{batch_id}-duplicate",
            today,
            [(ITEMS[0][2], ITEMS[0][1], 1)],
        )
        before_duplicate = client.get(f"/items/{ITEMS[0][0]}").json()["on_hand"]
        first = _post_receipt(client, duplicate_body, secret)
        replay = _post_receipt(client, duplicate_body, secret)
        first.raise_for_status()
        replay.raise_for_status()
        after_duplicate = client.get(f"/items/{ITEMS[0][0]}").json()["on_hand"]
        results["duplicate_retry"] = {
            "first_processed": first.json()["processed"],
            "retry_duplicates": replay.json()["duplicates"],
            "stock_decreased_once": before_duplicate - after_duplicate == 1,
        }
        assert first.json()["processed"] == 1
        assert replay.json()["duplicates"] == 1
        assert before_duplicate - after_duplicate == 1

        original_sale_id = f"sim-{batch_id}-refund-original"
        original_sale = _receipt(
            original_sale_id,
            today,
            [(ITEMS[0][2], ITEMS[0][1], 1)],
        )
        original_response = _post_receipt(client, original_sale, secret)
        original_response.raise_for_status()
        refund = _receipt(
            f"sim-{batch_id}-refund",
            today,
            [(ITEMS[0][2], ITEMS[0][1], 1)],
            receipt_type="REFUND",
        )
        before_refund = client.get(f"/items/{ITEMS[0][0]}").json()["on_hand"]
        refund_response = _post_receipt(client, refund, secret)
        refund_response.raise_for_status()
        after_refund = client.get(f"/items/{ITEMS[0][0]}").json()["on_hand"]
        original_movement = client.post(
            f"/items/{ITEMS[0][0]}/movements",
            headers={
                "Idempotency-Key": (
                    f"loyverse:{original_sale_id}:{ITEMS[0][2]}"
                )
            },
            json={"delta": -1, "reason": "POS sale: loyverse"},
        )
        results["refund"] = {
            "processed": refund_response.json()["processed"],
            "stock_restored": after_refund == before_refund,
            "original_sale_movement_still_exists": original_movement.status_code == 200,
            "compensating_movement_delta": 1,
        }
        assert original_response.json()["processed"] == 1
        assert after_refund == before_refund
        assert original_movement.status_code == 200

        unmapped = _receipt(
            f"sim-{batch_id}-unmapped",
            today,
            [("new-brand-item", "Unmapped Brand Item", 1)],
        )
        unmapped_response = _post_receipt(client, unmapped, secret)
        unmapped_response.raise_for_status()
        unresolved = client.get("/pos/unmapped", params={"provider": "loyverse"})
        unresolved.raise_for_status()
        results["unmapped"] = {
            "http_status": unmapped_response.status_code,
            "appears_in_quarantine": any(
                entry["external_item_id"] == "new-brand-item"
                for entry in unresolved.json()
            ),
        }
        assert unmapped_response.status_code == 200
        assert results["unmapped"]["appears_in_quarantine"] is True

        invalid = client.post(
            "/webhooks/pos/loyverse",
            content=unmapped,
            headers={"Content-Type": "application/json", "X-Loyverse-Signature": "invalid"},
        )
        results["invalid_signature"] = {"http_status": invalid.status_code}
        assert invalid.status_code == 401

        muffin_forecast = client.get(f"/items/{ITEMS[0][0]}/forecast")
        muffin_inventory = client.get(f"/analytics/items/{ITEMS[0][0]}/inventory")
        muffin_forecast.raise_for_status()
        muffin_inventory.raise_for_status()
        results["forecast"] = muffin_forecast.json()
        results["inventory_analytics"] = muffin_inventory.json()

    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
