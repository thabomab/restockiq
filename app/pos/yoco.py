import base64
import hashlib
import hmac
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx
from fastapi import HTTPException

from app.pos.base import PosLineItemEvent, WebhookAuthenticationError


class OrderFetcher(Protocol):
    def fetch_order(self, order_id: str) -> dict[str, Any]: ...


class HttpOrderFetcher:
    def __init__(self, api_key: str, api_base_url: str) -> None:
        self.api_key = api_key
        self.api_base_url = api_base_url.rstrip("/")

    def fetch_order(self, order_id: str) -> dict[str, Any]:
        if not self.api_key:
            raise HTTPException(status_code=503, detail="YOCO_API_KEY is not configured")
        response = httpx.get(
            f"{self.api_base_url}/orders/{order_id}",
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=10.0,
        )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise ValueError("Yoco order response must be an object")
        return body


class YocoAdapter:
    def __init__(
        self,
        order_fetcher: OrderFetcher,
        timestamp_tolerance_seconds: int = 300,
        clock: Any = time.time,
    ) -> None:
        self.order_fetcher = order_fetcher
        self.timestamp_tolerance_seconds = timestamp_tolerance_seconds
        self.clock = clock

    def verify_signature(
        self, raw_body: bytes, headers: Mapping[str, str], secret: str
    ) -> None:
        webhook_id = headers.get("webhook-id")
        timestamp = headers.get("webhook-timestamp")
        signatures = headers.get("webhook-signature")
        if not webhook_id or not timestamp or not signatures:
            raise WebhookAuthenticationError("Missing Standard Webhooks signature headers")
        try:
            timestamp_seconds = int(timestamp)
        except ValueError as error:
            raise WebhookAuthenticationError("Invalid webhook timestamp") from error
        if abs(self.clock() - timestamp_seconds) > self.timestamp_tolerance_seconds:
            raise WebhookAuthenticationError("Webhook timestamp is outside the replay window")

        key = _decode_secret(secret)
        try:
            body_text = raw_body.decode("utf-8")
        except UnicodeDecodeError as error:
            raise WebhookAuthenticationError("Webhook body is not valid UTF-8") from error
        signed_content = f"{webhook_id}.{timestamp}.{body_text}".encode()
        expected = base64.b64encode(
            hmac.new(key, signed_content, hashlib.sha256).digest()
        ).decode("ascii")
        valid = False
        for signature in signatures.split():
            version, separator, value = signature.partition(",")
            if version == "v1" and separator:
                valid = hmac.compare_digest(value, expected) or valid
        if not valid:
            raise WebhookAuthenticationError("Invalid Yoco signature")

    def parse_events(
        self, payload: dict[str, object], headers: Mapping[str, str]
    ) -> list[PosLineItemEvent]:
        order_id = payload.get("id") or payload.get("order_id")
        if not order_id:
            raise ValueError("Yoco webhook payload must contain an order id")
        order = self.order_fetcher.fetch_order(str(order_id))
        occurred_at = _parse_datetime(
            order.get("createdAt")
            or order.get("created_at")
            or datetime.fromtimestamp(int(headers["webhook-timestamp"]), UTC).isoformat()
        )
        event_type = _event_type(str(payload.get("type", payload.get("event", "SALE"))))
        line_items = order.get("line_items", order.get("lineItems", order.get("items")))
        if not isinstance(line_items, list):
            raise ValueError("Fetched Yoco order must contain line items")

        events: list[PosLineItemEvent] = []
        for line in line_items:
            if not isinstance(line, dict):
                raise ValueError("Yoco order line item must be an object")
            external_item_id = (
                line.get("item_id")
                or line.get("productId")
                or line.get("variant_id")
                or line.get("id")
            )
            if not external_item_id:
                raise ValueError("Yoco order line item is missing its item id")
            events.append(
                PosLineItemEvent(
                    provider="yoco",
                    external_event_id=str(order_id),
                    external_item_id=str(external_item_id),
                    external_item_name=line.get("item_name") or line.get("name"),
                    event_type=event_type,
                    quantity=int(line.get("quantity", 0)),
                    occurred_at=occurred_at,
                    raw_payload=payload,
                )
            )
        return events


def _decode_secret(secret: str) -> bytes:
    encoded = secret.removeprefix("whsec_")
    try:
        return base64.b64decode(encoded, validate=True)
    except ValueError:
        return secret.encode("utf-8")


def _parse_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("Yoco order timestamp must be an ISO-8601 string")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _event_type(value: str) -> str:
    normalized = value.upper()
    if "REFUND" in normalized:
        return "REFUND"
    if "VOID" in normalized:
        return "VOID"
    return "SALE"
