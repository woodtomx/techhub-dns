"""Join the existing production and dev retry queues without replacing their data."""
from alembic import op
import sqlalchemy as sa

revision = "0029_merge_fedex_production"
down_revision = ("0028_active_shipping_catalog", "0024_prod_inflow_order_retries")
branch_labels = None
depends_on = None


def upgrade():
    inspector = sa.inspect(op.get_bind())
    columns = {col["name"] for col in inspector.get_columns("inflow_order_retries")}
    required = {"key", "sales_order_id", "order_number", "next_attempt_at", "attempts", "generation", "claim_token"}
    indexes = inspector.get_indexes("inflow_order_retries")
    if not required <= columns or not any(index["column_names"] == ["next_attempt_at"] for index in indexes):
        raise RuntimeError("Unexpected inFlow retry queue schema. Inspect the existing queue before continuing.")


def downgrade():
    # Both histories own this table. Either older downgrade would discard pending work.
    raise RuntimeError("Keep the merged retry queue. Roll back the application or restore a verified backup.")
