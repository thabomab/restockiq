import base64
import hashlib
import hmac
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.pos.base import PosLineItemEvent, WebhookAuthenticationError


class LoyverseAdapter:
    def verify_signature(
        self, raw_body: bytes, headers: Mapping[str, str], secret: str
    ) -> None:
        # Loyverse's webhook signature header uses HMAC-SHA1 over the raw body.
        supplied = headers.get("x-loyverse-signature")
        if not supplied:
            raise WebhookAuthenticationError("Missing X-Loyverse-Signature")
        digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha1).digest()
        candidates = (
            base64.b64encode(digest).decode("ascii"),
            digest.hex(),
        )
        if not any(hmac.compare_digest(supplied, candidate) for candidate in candidates):
            raise WebhookAuthenticationError("Invalid Loyverse signature")

    def parse_events(
        self, payload: dict[str, object], headers: Mapping[str, str]
    ) -> list[PosLineItemEvent]:
        receipts = payload.get("receipts")
        if receipts is None and "receipt" in payload:
            receipts = [payload["receipt"]]
        if not isinstance(receipts, list):
            raise ValueError("Loyverse payload must contain receipts")

        events: list[PosLineItemEvent] = []
        for receipt_value in receipts:
            if not isinstance(receipt_value, dict):
                raise ValueError("Loyverse receipt must be an object")
            receipt: dict[str, Any] = receipt_value
            receipt_id = receipt.get("id") or receipt.get("receipt_number")
            if not receipt_id:
                raise ValueError("Loyverse receipt is missing id and receipt_number")
            occurred_at = _parse_datetime(receipt.get("receipt_date"))
            receipt_type = str(receipt.get("receipt_type", "SALE")).upper()
            event_type = _event_type(receipt_type)
            line_items = receipt.get("line_items")
            if not isinstance(line_items, list):
                raise ValueError("Loyverse receipt must contain line_items")
            for line in line_items:
                if not isinstance(line, dict):
                    raise ValueError("Loyverse line item must be an object")
                external_item_id = line.get("item_id") or line.get("variant_id")
                if not external_item_id:
                    raise ValueError("Loyverse line item is missing item_id and variant_id")
                events.append(
                    PosLineItemEvent(
                        provider="loyverse",
                        external_event_id=str(receipt_id),
                        external_item_id=str(external_item_id),
                        external_item_name=line.get("item_name"),
                        event_type=event_type,
                        quantity=int(line.get("quantity", 0)),
                        occurred_at=occurred_at,
                        raw_payload=payload,
                    )
                )
        return events


def _parse_datetime(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Loyverse receipt_date must be an ISO-8601 string")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _event_type(value: str) -> str:
    if "REFUND" in value:
        return "REFUND"
    if "VOID" in value:
        return "VOID"
    return "SALE"
