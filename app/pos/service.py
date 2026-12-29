import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import DailySales, InventoryItem, PosSkuMapping, StockMovement, UnmappedPosEvent
from app.pos.base import PosLineItemEvent

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestionResult:
    status: str
    sku: str | None = None


def record_stock_movement(
    session: Session,
    item: InventoryItem,
    delta: int,
    idempotency_key: str,
    reason: str,
    created_at: datetime | None = None,
) -> StockMovement:
    movement = StockMovement(
        sku=item.sku,
        delta=delta,
        idempotency_key=idempotency_key,
        reason=reason,
        created_at=created_at or datetime.now(UTC),
    )
    item.on_hand += delta
    session.add(movement)
    return movement


def record_daily_sales(
    session: Session,
    sku: str,
    sales_date: date,
    sold_units: int,
    stockout: bool = False,
) -> DailySales:
    observation = session.scalar(
        select(DailySales).where(
            DailySales.sku == sku,
            DailySales.sales_date == sales_date,
        )
    )
    if observation is None:
        observation = DailySales(
            sku=sku,
            sales_date=sales_date,
            sold_units=sold_units,
            stockout=stockout,
        )
        session.add(observation)
    else:
        observation.sold_units = sold_units
        observation.stockout = stockout
    return observation


def _adjust_daily_sales(
    session: Session, sku: str, sales_date: date, delta: int
) -> None:
    observation = session.scalar(
        select(DailySales).where(
            DailySales.sku == sku,
            DailySales.sales_date == sales_date,
        )
    )
    if observation is None:
        if delta > 0:
            record_daily_sales(session, sku, sales_date, delta)
        return
    # Refunds and voids reverse recognized daily demand but never make it negative.
    observation.sold_units = max(0, observation.sold_units + delta)


def _idempotency_key(event: PosLineItemEvent) -> str:
    return f"{event.provider}:{event.external_event_id}:{event.external_item_id}"


def _find_movement(session: Session, event: PosLineItemEvent) -> StockMovement | None:
    return session.scalar(
        select(StockMovement).where(
            StockMovement.idempotency_key == _idempotency_key(event)
        )
    )


def _find_quarantine(
    session: Session, event: PosLineItemEvent
) -> UnmappedPosEvent | None:
    return session.scalar(
        select(UnmappedPosEvent).where(
            UnmappedPosEvent.provider == event.provider,
            UnmappedPosEvent.external_event_id == event.external_event_id,
            UnmappedPosEvent.external_item_id == event.external_item_id,
        )
    )


def _save_quarantine(
    session: Session,
    event: PosLineItemEvent,
    status: str,
    detail: str,
    quarantine_id: int | None,
) -> UnmappedPosEvent:
    record = session.get(UnmappedPosEvent, quarantine_id) if quarantine_id else None
    if record is None:
        record = _find_quarantine(session, event)
    if record is None:
        record = UnmappedPosEvent(
            provider=event.provider,
            external_event_id=event.external_event_id,
            external_item_id=event.external_item_id,
            external_item_name=event.external_item_name,
            event_type=event.event_type,
            quantity=event.quantity,
            occurred_at=event.occurred_at,
            status=status,
            detail=detail,
            raw_payload=event.raw_payload,
            created_at=datetime.now(UTC),
        )
        session.add(record)
    else:
        record.status = status
        record.detail = detail
    return record


def _resolve_quarantine(
    session: Session,
    event: PosLineItemEvent,
    sku: str,
    quarantine_id: int | None,
) -> None:
    record = session.get(UnmappedPosEvent, quarantine_id) if quarantine_id else None
    if record is None:
        record = _find_quarantine(session, event)
    if record is not None:
        record.status = "RESOLVED"
        record.resolved_sku = sku
        record.detail = None


def process_pos_event(
    session: Session,
    event: PosLineItemEvent,
    sku_override: str | None = None,
    quarantine_id: int | None = None,
) -> IngestionResult:
    key = _idempotency_key(event)
    try:
        existing_movement = _find_movement(session, event)
        if existing_movement is not None:
            _resolve_quarantine(
                session, event, existing_movement.sku, quarantine_id
            )
            session.commit()
            return IngestionResult("duplicate", existing_movement.sku)

        if sku_override is None:
            mapping = session.scalar(
                select(PosSkuMapping)
                .where(
                    PosSkuMapping.provider == event.provider,
                    PosSkuMapping.external_item_id == event.external_item_id,
                )
                .with_for_update()
            )
            if mapping is None or not mapping.is_active:
                detail = "No active POS SKU mapping exists"
                _save_quarantine(session, event, "UNMAPPED", detail, quarantine_id)
                session.commit()
                return IngestionResult("unmapped")
            sku = mapping.sku
            multiplier = mapping.unit_multiplier
        else:
            sku = sku_override
            multiplier = 1

        item = session.scalar(
            select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
        )
        if item is None:
            raise ValueError(f"Unknown internal SKU: {sku}")

        units = event.quantity * multiplier
        delta = -units if event.event_type == "SALE" else units
        if delta < 0 and item.on_hand + delta < 0:
            detail = (
                f"Sale requires {units} units but only {item.on_hand} are on hand; "
                "check for an unrecorded restock or an incorrect POS mapping"
            )
            _save_quarantine(
                session, event, "STOCK_DISCREPANCY", detail, quarantine_id
            )
            logger.warning(
                "STOCK_DISCREPANCY",
                extra={
                    "status": "STOCK_DISCREPANCY",
                    "provider": event.provider,
                    "external_event_id": event.external_event_id,
                    "external_item_id": event.external_item_id,
                    "sku": sku,
                    "required_units": units,
                    "available_units": item.on_hand,
                },
            )
            session.commit()
            return IngestionResult("discrepancy", sku)

        reason = f"POS {event.event_type.lower()}: {event.provider}"
        record_stock_movement(
            session,
            item,
            delta,
            key,
            reason,
            created_at=event.occurred_at,
        )
        if event.event_type == "SALE":
            _adjust_daily_sales(session, sku, event.occurred_at.date(), units)
        else:
            _adjust_daily_sales(session, sku, event.occurred_at.date(), -units)

        _resolve_quarantine(session, event, sku, quarantine_id)
        session.commit()
        return IngestionResult("processed", sku)
    except IntegrityError:
        session.rollback()
        if _find_movement(session, event) is not None:
            return IngestionResult("duplicate")
        quarantined = _find_quarantine(session, event)
        if quarantined is not None:
            return IngestionResult(
                "discrepancy"
                if quarantined.status == "STOCK_DISCREPANCY"
                else "unmapped"
            )
        raise
