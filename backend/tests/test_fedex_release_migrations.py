"""Rehearse the release from both existing Alembic heads on isolated SQLite files."""
import os
from pathlib import Path
import subprocess
import sys

import pytest
import sqlalchemy as sa


@pytest.mark.parametrize("source", ["0024_prod_inflow_order_retries", "0028_active_shipping_catalog"])
def test_merge_preserves_retry_rows_and_shipments(tmp_path, source):
    url = f"sqlite:///{tmp_path / 'release.db'}"
    engine = sa.create_engine(url)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE orders (id VARCHAR(36) PRIMARY KEY)")

    def migrate(*args):
        subprocess.run([sys.executable, "-m", "alembic", *args], cwd=Path(__file__).resolve().parents[1],
                       env={**os.environ, "DATABASE_URL": url}, check=True)

    migrate("stamp", "0023_delivery_evidence")
    migrate("upgrade", source)
    with engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO inflow_order_retries "
                             "(`key`, next_attempt_at, attempts, generation) VALUES ('pending', CURRENT_TIMESTAMP, 4, 7)")
        if source.startswith("0028"):
            conn.exec_driver_sql("INSERT INTO shipping_products (product_id, name, updated_at, weight_lb, inflow_active) "
                                 "VALUES ('existing', 'Saved', CURRENT_TIMESTAMP, 3.25, 1)")
    migrate("upgrade", "head")
    migrate("upgrade", "head")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalars().all() == ["0029_merge_fedex_production"]
        assert conn.exec_driver_sql("SELECT attempts, generation FROM inflow_order_retries").all() == [(4, 7)]
        assert {"shipping_products", "shipments", "shipment_orders", "shipping_contacts"} <= set(sa.inspect(conn).get_table_names())
        if source.startswith("0028"):
            assert conn.exec_driver_sql("SELECT weight_lb FROM shipping_products").scalar_one() == 3.25
    engine.dispose()
