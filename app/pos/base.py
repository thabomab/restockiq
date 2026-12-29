from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator


class WebhookAuthenticationError(ValueError):
    """A POS webhook did not pass provider signature validation."""


class PosLineItemEvent(BaseModel):
    provider: str = Field(min_length=1, max_length=20)
    external_event_id: str = Field(min_length=1, max_length=50)
    external_item_id: str = Field(min_length=1, max_length=50)
    external_item_name: str | None = Field(default=None, max_length=200)
    event_type: Literal["SALE", "REFUND", "VOID"]
    quantity: int = Field(gt=0)
    occurred_at: datetime
    raw_payload: dict[str, object]

    model_config = ConfigDict(extra="forbid")

    @field_validator("occurred_at")
    @classmethod
    def require_aware_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
        return value.astimezone(UTC)


class PosAdapter(Protocol):
    def verify_signature(
        self, raw_body: bytes, headers: Mapping[str, str], secret: str
    ) -> None: ...

    def parse_events(
        self, payload: dict[str, object], headers: Mapping[str, str]
    ) -> list[PosLineItemEvent]: ...
