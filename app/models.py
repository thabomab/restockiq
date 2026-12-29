from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, UniqueConstraint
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

