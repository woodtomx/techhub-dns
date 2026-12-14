"""Mark membership of the last successful active inFlow shipping catalog."""
from alembic import op
import sqlalchemy as sa

revision = "0028_active_shipping_catalog"
down_revision = "0027_inflow_order_retries"
branch_labels = None
depends_on = None


def upgrade():
    # Legacy rows include past orders. Only a complete inFlow refresh confirms membership.
    op.add_column("shipping_products", sa.Column(
        "inflow_active", sa.Boolean(), nullable=False, server_default=sa.false()
    ))


def downgrade():
    op.drop_column("shipping_products", "inflow_active")
