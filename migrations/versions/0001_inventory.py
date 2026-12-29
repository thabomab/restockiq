"""Create inventory and demand history tables."""

import sqlalchemy as sa
from alembic import op

revision = "0001_inventory"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "inventory_items",
        sa.Column("sku", sa.String(length=64), primary_key=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("on_hand", sa.Integer(), nullable=False),
        sa.Column("lead_time_days", sa.Integer(), nullable=True),
        sa.Column("target_cover_days", sa.Integer(), nullable=True),
    )
    op.create_table(
        "stock_movements",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "sku", sa.String(length=64), sa.ForeignKey("inventory_items.sku"), nullable=False
        ),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("idempotency_key", name="uq_stock_movements_idempotency_key"),
    )
    op.create_table(
        "daily_sales",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "sku", sa.String(length=64), sa.ForeignKey("inventory_items.sku"), nullable=False
        ),
        sa.Column("sales_date", sa.Date(), nullable=False),
        sa.Column("sold_units", sa.Integer(), nullable=False),
        sa.Column("stockout", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("sku", "sales_date", name="uq_daily_sales_sku_date"),
    )


def downgrade() -> None:
    op.drop_table("daily_sales")
    op.drop_table("stock_movements")
    op.drop_table("inventory_items")

