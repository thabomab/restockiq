from datetime import date, timedelta
from typing import Any

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.forecast import build_forecast
from app.models import DailySales, InventoryItem


class ItemToolArguments(BaseModel):
    sku: str = Field(min_length=1, max_length=64)

    model_config = ConfigDict(extra="forbid")


class StockoutToolArguments(ItemToolArguments):
    days: int = Field(default=30, ge=1, le=365)


TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "get_item_inventory",
            "description": "Read current on-hand stock and reorder configuration for one SKU.",
            "parameters": {
                "type": "object",
                "properties": {"sku": {"type": "string"}},
                "required": ["sku"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_forecast",
            "description": "Read a demand forecast and days-of-cover for one SKU.",
            "parameters": {
                "type": "object",
                "properties": {"sku": {"type": "string"}},
                "required": ["sku"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_stockout_summary",
            "description": "Read recorded sales and stockout-day counts for one SKU.",
            "parameters": {
                "type": "object",
                "properties": {
                    "sku": {"type": "string"},
                    "days": {"type": "integer", "minimum": 1, "maximum": 365},
                },
                "required": ["sku"],
                "additionalProperties": False,
            },
        },
    },
]


def _item(session: Session, sku: str) -> InventoryItem:
    item = session.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Unknown SKU: {sku}")
    return item


def get_item_inventory(session: Session, sku: str) -> dict[str, Any]:
    item = _item(session, sku)
    return {
        "sku": item.sku,
        "name": item.name,
        "on_hand": item.on_hand,
        "lead_time_days": item.lead_time_days,
        "target_cover_days": item.target_cover_days,
    }


def get_forecast(session: Session, sku: str) -> dict[str, Any]:
    item = _item(session, sku)
    return build_forecast(session, item).model_dump(mode="json")


def get_stockout_summary(
    session: Session, sku: str, days: int = 30, today: date | None = None
) -> dict[str, Any]:
    item = _item(session, sku)
    as_of = today or date.today()
    cutoff = as_of - timedelta(days=days - 1)
    observations = list(
        session.scalars(
            select(DailySales).where(
                DailySales.sku == sku,
                DailySales.sales_date >= cutoff,
                DailySales.sales_date <= as_of,
            )
        )
    )
    return {
        "sku": item.sku,
        "days": days,
        "recorded_days": len(observations),
        "recorded_sold_units": sum(o.sold_units for o in observations),
        "stockout_days": sum(o.stockout for o in observations),
    }


def execute_read_only_tool(
    session: Session, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    argument_model = {
        "get_item_inventory": ItemToolArguments,
        "get_forecast": ItemToolArguments,
        "get_stockout_summary": StockoutToolArguments,
    }.get(name)
    if argument_model is None:
        raise HTTPException(status_code=400, detail="Unsupported analytics tool")
    try:
        validated = argument_model.model_validate(arguments)
    except ValidationError as error:
        raise HTTPException(status_code=400, detail="Invalid analytics tool arguments") from error

    if name == "get_item_inventory":
        return get_item_inventory(session, validated.sku)
    if name == "get_forecast":
        return get_forecast(session, validated.sku)
    if not isinstance(validated, StockoutToolArguments):
        raise HTTPException(status_code=400, detail="Invalid analytics tool arguments")
    return get_stockout_summary(session, validated.sku, validated.days)

