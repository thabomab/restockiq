from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class InventoryItem(Base):
    __tablename__ = "inventory_items"

    sku: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    on_hand: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lead_time_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_cover_days: Mapped[int | None] = mapped_column(Integer, nullable=True)

    movements: Mapped[list["StockMovement"]] = relationship(back_populates="item")
    sales: Mapped[list["DailySales"]] = relationship(back_populates="item")


class StockMovement(Base):
    __tablename__ = "stock_movements"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_stock_movements_idempotency_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku: Mapped[str] = mapped_column(ForeignKey("inventory_items.sku"), nullable=False)
    delta: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    item: Mapped[InventoryItem] = relationship(back_populates="movements")


class DailySales(Base):
    __tablename__ = "daily_sales"
    __table_args__ = (UniqueConstraint("sku", "sales_date", name="uq_daily_sales_sku_date"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sku: Mapped[str] = mapped_column(ForeignKey("inventory_items.sku"), nullable=False)
    sales_date: Mapped[date] = mapped_column(Date, nullable=False)
    sold_units: Mapped[int] = mapped_column(Integer, nullable=False)
    stockout: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    item: Mapped[InventoryItem] = relationship(back_populates="sales")


class PosSkuMapping(Base):
    __tablename__ = "pos_sku_mappings"
    __table_args__ = (
        UniqueConstraint("provider", "external_item_id", name="uq_pos_mapping_provider_item"),
        CheckConstraint("unit_multiplier >= 1", name="ck_pos_mapping_multiplier_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    external_item_id: Mapped[str] = mapped_column(String(50), nullable=False)
    external_item_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    sku: Mapped[str] = mapped_column(ForeignKey("inventory_items.sku"), nullable=False)
    unit_multiplier: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UnmappedPosEvent(Base):
    __tablename__ = "unmapped_pos_events"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "external_event_id",
            "external_item_id",
            name="uq_unmapped_pos_event_provider_event_item",
        ),
        CheckConstraint("quantity > 0", name="ck_unmapped_pos_event_quantity_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    external_event_id: Mapped[str] = mapped_column(String(50), nullable=False)
    external_item_id: Mapped[str] = mapped_column(String(50), nullable=False)
    external_item_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    event_type: Mapped[str] = mapped_column(String(10), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    raw_payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    resolved_sku: Mapped[str | None] = mapped_column(
        ForeignKey("inventory_items.sku"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

