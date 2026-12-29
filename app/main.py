from datetime import UTC, datetime

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.analytics import get_item_inventory, get_stockout_summary
from app.assistant import answer_query
from app.db import get_session
from app.forecast import build_forecast
from app.models import DailySales, InventoryItem, StockMovement
from app.schemas import (
    AssistantQuery,
    ForecastRead,
    ItemCreate,
    ItemRead,
    MovementCreate,
    MovementRead,
    SalesCreate,
)

app = FastAPI(
    title="RestockIQ",
    description="Inventory management and stockout-aware demand forecasting API.",
    version="0.1.0",
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/items", response_model=ItemRead, status_code=status.HTTP_201_CREATED)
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


@app.get("/items/{sku}", response_model=ItemRead)
def read_item(sku: str, session: Session = Depends(get_session)) -> InventoryItem:
    item = session.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="Unknown SKU")
    return item


@app.post(
    "/items/{sku}/movements",
    response_model=MovementRead,
    status_code=status.HTTP_201_CREATED,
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

    movement = StockMovement(
        sku=sku,
        delta=payload.delta,
        idempotency_key=idempotency_key,
        reason=payload.reason,
        created_at=datetime.now(UTC),
    )
    item.on_hand += payload.delta
    session.add(movement)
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


@app.post("/items/{sku}/sales", status_code=status.HTTP_204_NO_CONTENT)
def record_sales(
    sku: str,
    payload: SalesCreate,
    session: Session = Depends(get_session),
) -> Response:
    if session.get(InventoryItem, sku) is None:
        raise HTTPException(status_code=404, detail="Unknown SKU")
    existing = session.scalar(
        select(DailySales).where(
            DailySales.sku == sku,
            DailySales.sales_date == payload.sales_date,
        )
    )
    if existing is None:
        session.add(
            DailySales(
                sku=sku,
                sales_date=payload.sales_date,
                sold_units=payload.sold_units,
                stockout=payload.stockout,
            )
        )
    else:
        existing.sold_units = payload.sold_units
        existing.stockout = payload.stockout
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
        existing.sold_units = payload.sold_units
        existing.stockout = payload.stockout
        session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/items/{sku}/forecast", response_model=ForecastRead)
def read_forecast(
    sku: str,
    horizon_days: int = Query(default=7, ge=1, le=35),
    session: Session = Depends(get_session),
) -> ForecastRead:
    item = session.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="Unknown SKU")
    return build_forecast(session, item, horizon_days=horizon_days)


@app.get("/analytics/items/{sku}/inventory")
def read_inventory_analytics(
    sku: str, session: Session = Depends(get_session)
) -> dict[str, object]:
    return get_item_inventory(session, sku)


@app.get("/analytics/items/{sku}/stockouts")
def read_stockout_analytics(
    sku: str, days: int = Query(default=30, ge=1, le=365), session: Session = Depends(get_session)
) -> dict[str, object]:
    return get_stockout_summary(session, sku, days=days)


@app.post("/assistant/query")
def query_assistant(
    payload: AssistantQuery,
    session: Session = Depends(get_session),
) -> dict[str, object]:
    question = payload.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="question must not be blank")
    return answer_query(session, question)

