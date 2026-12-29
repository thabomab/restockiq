"""Add POS SKU mappings and webhook quarantine."""

import sqlalchemy as sa
from alembic import op

revision = "0002_pos_webhooks"
down_revision = "0001_inventory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pos_sku_mappings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("external_item_id", sa.String(length=50), nullable=False),
        sa.Column("external_item_name", sa.String(length=200), nullable=True),
        sa.Column(
            "sku", sa.String(length=64), sa.ForeignKey("inventory_items.sku"), nullable=False
        ),
        sa.Column("unit_multiplier", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "provider", "external_item_id", name="uq_pos_mapping_provider_item"
        ),
        sa.CheckConstraint("unit_multiplier >= 1", name="ck_pos_mapping_multiplier_positive"),
    )
    op.create_table(
        "unmapped_pos_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("external_event_id", sa.String(length=50), nullable=False),
        sa.Column("external_item_id", sa.String(length=50), nullable=False),
        sa.Column("external_item_name", sa.String(length=200), nullable=True),
        sa.Column("event_type", sa.String(length=10), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.Column(
            "resolved_sku",
            sa.String(length=64),
            sa.ForeignKey("inventory_items.sku"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "provider",
            "external_event_id",
            "external_item_id",
            name="uq_unmapped_pos_event_provider_event_item",
        ),
        sa.CheckConstraint("quantity > 0", name="ck_unmapped_pos_event_quantity_positive"),
    )


def downgrade() -> None:
    op.drop_table("unmapped_pos_events")
    op.drop_table("pos_sku_mappings")
