import json
import logging
from datetime import UTC, datetime
from typing import Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.analytics import get_item_inventory, get_stockout_summary
from app.assistant import answer_query
from app.config import settings
from app.db import get_session
from app.forecast import build_forecast
from app.models import (
    DailySales,
    InventoryItem,
    PosSkuMapping,
    StockMovement,
    UnmappedPosEvent,
)
from app.pos.base import PosAdapter, PosLineItemEvent, WebhookAuthenticationError
from app.pos.loyverse import LoyverseAdapter
from app.pos.service import process_pos_event, record_daily_sales, record_stock_movement
from app.pos.yoco import HttpOrderFetcher, YocoAdapter
from app.schemas import (
    AssistantQuery,
    ForecastRead,
    ItemCreate,
    ItemRead,
    MovementCreate,
    MovementRead,
    PosMappingCreate,
    PosMappingRead,
    ResolvePosEvent,
    SalesCreate,
    UnmappedPosEventRead,
)

logger = logging.getLogger(__name__)

app = FastAPI(
    title="RestockIQ",
    description="Inventory management and stockout-aware demand forecasting API.",
    version="0.1.0",
    openapi_tags=[
        {"name": "Inventory", "description": "Items, stock movements, and sales history."},
        {"name": "Forecasts", "description": "Demand forecasts."},
        {"name": "Analytics", "description": "Inventory and stockout analytics."},
        {"name": "Assistant", "description": "Read-only inventory assistant."},
        {"name": "POS", "description": "POS mappings, webhooks, and quarantined events."},
    ],
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/items",
    response_model=ItemRead,
    status_code=status.HTTP_201_CREATED,
    tags=["Inventory"],
)
def create_item(payload: ItemCreate, session: Session = Depends(get_session)) -> InventoryItem:
    item = InventoryItem(
        sku=payload.sku,
        name=payload.name,
        on_hand=payload.opening_stock,
        lead_time_days=payload.lead_time_days,
        target_cover_days=payload.target_cover_days,
    )
    session.add(item)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail="SKU already exists") from error
    session.refresh(item)
    return item


@app.get("/items/{sku}", response_model=ItemRead, tags=["Inventory"])
def read_item(sku: str, session: Session = Depends(get_session)) -> InventoryItem:
    item = session.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="Unknown SKU")
    return item


@app.post(
    "/items/{sku}/movements",
    response_model=MovementRead,
    status_code=status.HTTP_201_CREATED,
    tags=["Inventory"],
)
def create_movement(
    sku: str,
    payload: MovementCreate,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    session: Session = Depends(get_session),
) -> StockMovement:
    if not idempotency_key or len(idempotency_key) > 128:
        raise HTTPException(
            status_code=400,
            detail="Idempotency-Key header is required and must be at most 128 characters",
        )
    if payload.delta == 0:
        raise HTTPException(status_code=422, detail="Movement delta cannot be zero")

    existing = session.scalar(
        select(StockMovement).where(StockMovement.idempotency_key == idempotency_key)
    )
    if existing is not None:
        if (
            existing.sku != sku
            or existing.delta != payload.delta
            or existing.reason != payload.reason
        ):
            raise HTTPException(
                status_code=409,
                detail="Idempotency-Key was already used for a different movement",
            )
        response.status_code = status.HTTP_200_OK
        return existing

    item = session.scalar(
        select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Unknown SKU")
    if item.on_hand + payload.delta < 0:
        raise HTTPException(status_code=409, detail="Movement would make stock negative")

    movement = record_stock_movement(
        session, item, payload.delta, idempotency_key, payload.reason
    )
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raced = session.scalar(
            select(StockMovement).where(StockMovement.idempotency_key == idempotency_key)
        )
        if raced is None:
            raise
        if raced.sku != sku or raced.delta != payload.delta or raced.reason != payload.reason:
            raise HTTPException(
                status_code=409,
                detail="Idempotency-Key was already used for a different movement",
            ) from error
        response.status_code = status.HTTP_200_OK
        return raced
    session.refresh(movement)
    return movement


@app.post(
    "/items/{sku}/sales",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Inventory"],
)
def record_sales(
    sku: str,
    payload: SalesCreate,
    session: Session = Depends(get_session),
) -> Response:
    if session.get(InventoryItem, sku) is None:
        raise HTTPException(status_code=404, detail="Unknown SKU")
    record_daily_sales(
        session, sku, payload.sales_date, payload.sold_units, payload.stockout
    )
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        existing = session.scalar(
            select(DailySales).where(
                DailySales.sku == sku,
                DailySales.sales_date == payload.sales_date,
            )
        )
        if existing is None:
            raise
        record_daily_sales(
            session, sku, payload.sales_date, payload.sold_units, payload.stockout
        )
        session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/items/{sku}/forecast", response_model=ForecastRead, tags=["Forecasts"])
def read_forecast(
    sku: str,
    horizon_days: int = Query(default=7, ge=1, le=35),
    session: Session = Depends(get_session),
) -> ForecastRead:
    item = session.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="Unknown SKU")
    return build_forecast(session, item, horizon_days=horizon_days)


@app.get("/analytics/items/{sku}/inventory", tags=["Analytics"])
def read_inventory_analytics(
    sku: str, session: Session = Depends(get_session)
) -> dict[str, object]:
    return get_item_inventory(session, sku)


@app.get("/analytics/items/{sku}/stockouts", tags=["Analytics"])
def read_stockout_analytics(
    sku: str, days: int = Query(default=30, ge=1, le=365), session: Session = Depends(get_session)
) -> dict[str, object]:
    return get_stockout_summary(session, sku, days=days)


@app.post("/assistant/query", tags=["Assistant"])
def query_assistant(
    payload: AssistantQuery,
    session: Session = Depends(get_session),
) -> dict[str, object]:
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="question must not be blank")
    return answer_query(session, question)


def _upsert_mapping(
    session: Session, payload: PosMappingCreate
) -> PosSkuMapping:
    if session.get(InventoryItem, payload.sku) is None:
        raise HTTPException(status_code=404, detail="Unknown SKU")
    provider = payload.provider.lower()
    mapping = session.scalar(
        select(PosSkuMapping).where(
            PosSkuMapping.provider == provider,
            PosSkuMapping.external_item_id == payload.external_item_id,
        )
    )
    now = datetime.now(UTC)
    if mapping is None:
        mapping = PosSkuMapping(
            provider=provider,
            external_item_id=payload.external_item_id,
            external_item_name=payload.external_item_name,
            sku=payload.sku,
            unit_multiplier=payload.unit_multiplier,
            is_active=payload.is_active,
            created_at=now,
            updated_at=now,
        )
        session.add(mapping)
    else:
        mapping.external_item_name = payload.external_item_name
        mapping.sku = payload.sku
        mapping.unit_multiplier = payload.unit_multiplier
        mapping.is_active = payload.is_active
        mapping.updated_at = now
    return mapping


@app.post(
    "/pos/mappings",
    response_model=PosMappingRead,
    status_code=status.HTTP_201_CREATED,
    tags=["POS"],
)
def create_pos_mapping(
    payload: PosMappingCreate, session: Session = Depends(get_session)
) -> PosSkuMapping:
    mapping = _upsert_mapping(session, payload)
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(
            status_code=409, detail="POS mapping conflicts with an existing row"
        ) from error
    session.refresh(mapping)
    return mapping


@app.get("/pos/mappings", response_model=list[PosMappingRead], tags=["POS"])
def list_pos_mappings(
    provider: str | None = Query(default=None, max_length=20),
    session: Session = Depends(get_session),
) -> list[PosSkuMapping]:
    query = select(PosSkuMapping).order_by(PosSkuMapping.id)
    if provider:
        query = query.where(PosSkuMapping.provider == provider.lower())
    return list(session.scalars(query))


@app.delete("/pos/mappings/{mapping_id}", status_code=status.HTTP_204_NO_CONTENT, tags=["POS"])
def deactivate_pos_mapping(
    mapping_id: int, session: Session = Depends(get_session)
) -> Response:
    mapping = session.get(PosSkuMapping, mapping_id)
    if mapping is None:
        raise HTTPException(status_code=404, detail="Unknown POS mapping")
    mapping.is_active = False
    mapping.updated_at = datetime.now(UTC)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/pos/unmapped", response_model=list[UnmappedPosEventRead], tags=["POS"])
def list_unmapped_pos_events(
    status_filter: Literal["UNMAPPED", "STOCK_DISCREPANCY", "RESOLVED"] | None = Query(
        default=None, alias="status"
    ),
    provider: str | None = Query(default=None, max_length=20),
    session: Session = Depends(get_session),
) -> list[UnmappedPosEvent]:
    query = select(UnmappedPosEvent).order_by(UnmappedPosEvent.created_at.desc())
    if status_filter is None:
        query = query.where(UnmappedPosEvent.status != "RESOLVED")
    else:
        query = query.where(UnmappedPosEvent.status == status_filter)
    if provider:
        query = query.where(UnmappedPosEvent.provider == provider.lower())
    return list(session.scalars(query))


@app.post(
    "/pos/unmapped/{event_id}/resolve",
    response_model=UnmappedPosEventRead,
    tags=["POS"],
)
def resolve_unmapped_pos_event(
    event_id: int,
    payload: ResolvePosEvent,
    session: Session = Depends(get_session),
) -> UnmappedPosEvent:
    record = session.get(UnmappedPosEvent, event_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Unknown quarantined POS event")
    if session.get(InventoryItem, payload.sku) is None:
        raise HTTPException(status_code=404, detail="Unknown SKU")

    if payload.create_mapping:
        _upsert_mapping(
            session,
            PosMappingCreate(
                provider=record.provider,
                external_item_id=record.external_item_id,
                external_item_name=record.external_item_name,
                sku=payload.sku,
            ),
        )
    event = PosLineItemEvent(
        provider=record.provider,
        external_event_id=record.external_event_id,
        external_item_id=record.external_item_id,
        external_item_name=record.external_item_name,
        event_type=record.event_type,
        quantity=record.quantity,
        occurred_at=(
            record.occurred_at.replace(tzinfo=UTC)
            if record.occurred_at.tzinfo is None
            else record.occurred_at
        ),
        raw_payload=record.raw_payload,
    )
    process_pos_event(session, event, sku_override=payload.sku, quarantine_id=record.id)
    session.refresh(record)
    return record


def _get_pos_adapter(provider: str) -> tuple[PosAdapter, str]:
    if provider == "loyverse":
        return LoyverseAdapter(), settings.pos_webhook_secret_loyverse
    if provider == "yoco":
        return (
            YocoAdapter(
                HttpOrderFetcher(settings.yoco_api_key, settings.yoco_api_base_url),
                timestamp_tolerance_seconds=settings.pos_webhook_timestamp_tolerance_seconds,
            ),
            settings.pos_webhook_secret_yoco,
        )
    raise HTTPException(status_code=404, detail="Unknown POS provider")


@app.post("/webhooks/pos/{provider}", tags=["POS"])
async def receive_pos_webhook(
    provider: str, request: Request, session: Session = Depends(get_session)
) -> dict[str, int | str]:
    normalized_provider = provider.lower()
    adapter, secret = _get_pos_adapter(normalized_provider)
    if not secret:
        raise HTTPException(status_code=503, detail="POS webhook secret is not configured")
    raw_body = await request.body()
    try:
        adapter.verify_signature(raw_body, request.headers, secret)
    except WebhookAuthenticationError as error:
        raise HTTPException(status_code=401, detail=str(error)) from error

    try:
        parsed_payload = json.loads(raw_body)
        if not isinstance(parsed_payload, dict):
            raise ValueError("Webhook JSON payload must be an object")
        events = adapter.parse_events(parsed_payload, request.headers)
    except HTTPException:
        raise
    except httpx.HTTPError as error:
        raise HTTPException(status_code=502, detail="Unable to fetch POS order details") from error
    except (ValueError, ValidationError) as error:
        raise HTTPException(status_code=422, detail="Invalid POS webhook payload") from error

    counts = {"processed": 0, "duplicates": 0, "unmapped": 0, "discrepancies": 0}
    for event in events:
        outcome = process_pos_event(session, event)
        if outcome.status == "processed":
            counts["processed"] += 1
        elif outcome.status == "duplicate":
            counts["duplicates"] += 1
        elif outcome.status == "unmapped":
            counts["unmapped"] += 1
        elif outcome.status == "discrepancy":
            counts["discrepancies"] += 1

    return {"provider": normalized_provider, "received": len(events), **counts}

