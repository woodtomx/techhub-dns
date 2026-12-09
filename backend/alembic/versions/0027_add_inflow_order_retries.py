"""Persist timed-out InFlow order lookups.

Revision ID: 0027_inflow_order_retries
Revises: 0026_shipping_delivery_merge
"""

from alembic import op
import sqlalchemy as sa


revision = "0027_inflow_order_retries"
down_revision = "0026_shipping_delivery_merge"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "inflow_order_retries",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("sales_order_id", sa.String(255), nullable=True),
        sa.Column("order_number", sa.String(255), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("claim_token", sa.String(36), nullable=True),
    )
    op.create_index(
        "ix_inflow_order_retries_next_attempt_at", "inflow_order_retries", ["next_attempt_at"]
    )


def downgrade():
    op.drop_table("inflow_order_retries")
