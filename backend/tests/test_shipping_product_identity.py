"""Regression coverage for Inflow HTML descriptions leaking into shipping labels."""

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models.order import Order
from app.models.shipment import ShippingProduct
from app.schemas.shipment import ProductWeightUpdate
from app.services.inflow_categories import INTERNAL_CATEGORY_ID, TESTING_CATEGORY_ID, excluded_from_shipping_catalog
from app.services.shipment_service import ShipmentService, shipping_items
from app.services.shipping_product_identity import product_identity
from app.services.shipping_weights import weight_import
from app.utils.exceptions import ConflictError, ExternalServiceError

SPEC = '<p><strong>Ports:</strong>2x HDMI<br>Weight: 35.93 lbs</p>'


def product_line(*, name="Dell UltraSharp 49 Monitor", description=SPEC, sku="DMU4924DW"):
    return {"productId": "monitor-id", "description": description,
        "product": {"name": name, "sku": sku}, "quantity": {"standardQuantity": "2"}}


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'products.sqlite'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    yield session
    session.close()
    engine.dispose()


def add_order(db, line, *, identifier="order-1", picks=None):
    order = Order(id=identifier, inflow_order_id=identifier, status="shipping", qa_method="Shipping",
        qa_completed_at=datetime.utcnow(), inflow_data={"lines": [line], "pickLines": picks or [line]})
    db.add(order)
    db.commit()
    return order


def test_order_product_name_beats_html_description_and_survives_partial_pick_metadata(db):
    order = add_order(db, product_line(), picks=[{
        "productId": "monitor-id", "product": {"sku": "DMU4924DW"},
        "description": SPEC, "quantity": {"standardQuantity": "2"}}])
    assert shipping_items(order) == [{"product_id": "monitor-id", "name": "Dell UltraSharp 49 Monitor",
        "sku": "DMU4924DW", "quantity": 2}]
    assert ShipmentService(db).catalog() == []


@pytest.mark.parametrize("description", [SPEC, '&lt;div&gt;Specifications&lt;/div&gt;',
    '&amp;lt;p&amp;gt;Specification text&amp;lt;/p&amp;gt;', '<img src=x onerror=alert(1)>', 'Ports: '+('HDMI ' * 100)])
def test_missing_name_uses_sku_instead_of_specifications(description):
    identity = product_identity("monitor-id", product_line(name="", description=description))
    assert identity.name == identity.sku == "DMU4924DW"


def test_product_name_entities_plain_description_and_id_fallback():
    assert product_identity("id", {"productName": "USB &amp; HDMI Dock", "description": SPEC}).name == "USB & HDMI Dock"
    assert product_identity("id", {"description": "6 Outlet Surge Protector, 6 Feet"}).name == "6 Outlet Surge Protector, 6 Feet"
    assert product_identity("id", {"description": SPEC}).name == "id"


def test_stored_html_name_is_corrected_on_read_without_changing_saved_weight(db):
    add_order(db, product_line())
    saved = ShippingProduct(product_id="monitor-id", name=SPEC, sku="DMU4924DW", weight_lb=Decimal("35.930"), inflow_active=True)
    db.add(saved);db.commit()
    result = ShipmentService(db).catalog()[0]
    assert result["name"] == "DMU4924DW"
    assert result["weight_lb"] == 35.93
    assert saved.name == SPEC and saved.weight_lb == Decimal("35.930")
    assert not db.is_modified(saved)


def test_stored_html_without_order_metadata_falls_back_to_sku(db):
    db.add(ShippingProduct(product_id="monitor-id", name=SPEC, sku="DMU4924DW", weight_lb=Decimal("35.930"), inflow_active=True))
    db.commit()
    assert ShipmentService(db).catalog()[0]["name"] == "DMU4924DW"
    assert ShipmentService(db).catalog()[0]["weight_lb"] == 35.93


def test_html_from_later_order_cannot_replace_actual_name(db):
    db.add(ShippingProduct(product_id="monitor-id", name="Current catalog monitor", inflow_active=True))
    add_order(db, product_line())
    add_order(db, product_line(name=""), identifier="order-2")
    assert ShipmentService(db).catalog()[0]["name"] == "Current catalog monitor"


def test_imported_catalog_name_is_used_in_queue_and_packing(db):
    order = add_order(db, product_line(name=""))
    db.add(ShippingProduct(product_id="monitor-id", name="Dell UltraSharp 49 Monitor", sku="DMU4924DW", weight_lb=Decimal("35.930")))
    db.commit()
    svc = ShipmentService(db)
    assert svc.workspace(order.id)["items"][0]["name"] == "Dell UltraSharp 49 Monitor"
    assert svc.workspace(order.id)["items"][0]["weight_lb"] == 35.93
    assert svc.shipping_queue()["orders"][0]["products"][0]["name"] == "Dell UltraSharp 49 Monitor"


def test_catalog_import_replaces_legacy_html_but_keeps_weight(db, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "inflow_api_key", "test-only")
    db.add(ShippingProduct(product_id="monitor-id", name=SPEC, sku="DMU4924DW", weight_lb=Decimal("35.930")))
    db.commit()
    client = httpx.Client
    def handler(request):
        records = [{"productId": "monitor-id", "name": "Dell UltraSharp 49 Monitor", "sku": "DMU4924DW", "description": SPEC}] if request.url.params["skip"] == "0" else []
        return httpx.Response(200, json=records)
    with patch("app.services.shipment_service.httpx.Client", side_effect=lambda **kwargs: client(transport=httpx.MockTransport(handler), **kwargs)):
        assert ShipmentService(db).import_catalog("admin") == 1
    saved = db.get(ShippingProduct, "monitor-id")
    assert saved.name == "Dell UltraSharp 49 Monitor"
    assert saved.weight_lb == Decimal("35.930")


def test_weight_save_cannot_create_products_or_replace_catalog_identity(db):
    svc = ShipmentService(db)
    update = ProductWeightUpdate(name=SPEC, sku="wrong", weight_lb=35.93)
    with pytest.raises(ConflictError):
        svc.save_weight("monitor-id", update, "admin")
    db.add(ShippingProduct(product_id="monitor-id", name="inFlow monitor", sku="DMU4924DW", inflow_active=True))
    db.commit()
    svc.save_weight("monitor-id", update, "admin")
    product = db.get(ShippingProduct, "monitor-id")
    assert (product.name, product.sku) == ("inFlow monitor", "DMU4924DW")
    assert product.weight_lb == Decimal("35.930")


def test_previous_sku_fallback_is_replaced_by_real_product_name():
    saved = SimpleNamespace(name="DMU4924DW", sku="DMU4924DW")
    assert product_identity("monitor-id", product_line(), saved).name == "Dell UltraSharp 49 Monitor"


def test_same_product_across_orders_shares_weight_but_duplicate_skus_remain_separate(db):
    add_order(db, product_line())
    add_order(db, product_line(), identifier="order-2")
    other = product_line(name="Different monitor sharing a vendor SKU")
    other["productId"] = "other-monitor-id"
    add_order(db, other, identifier="order-3")
    db.add_all([
        ShippingProduct(product_id="monitor-id", name="Dell UltraSharp 49 Monitor", sku="DMU4924DW", weight_lb=Decimal("35.930"), inflow_active=True),
        ShippingProduct(product_id="other-monitor-id", name="Other monitor", sku="DMU4924DW", weight_lb=Decimal("20.000"), inflow_active=True)])
    db.commit()
    products = {product["product_id"]: product for product in ShipmentService(db).catalog()}
    assert len(products) == 2
    assert products["monitor-id"]["weight_lb"] == 35.93
    assert products["other-monitor-id"]["weight_lb"] == 20


def test_refresh_replaces_membership_only_after_last_page_and_keeps_weights(db, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "inflow_api_key", "test-only")
    db.add(ShippingProduct(product_id="retired", name="Old", sku="OLD", weight_lb=12, inflow_active=True))
    db.commit()
    add_order(db, product_line())
    svc = ShipmentService(db)
    uid = "c8e916b0-61a3-419a-8a9f-554bd53f1285"
    records = [{"productId": uid, "name": "Dock", "sku": None, "isActive": True},
               {"productId": "inactive", "name": "Inactive", "isActive": False},
               {"productId": "service", "name": "Labor", "isService": True},
               {"productId": "monitor-id", "name": "Current monitor", "sku": "NEW"}]
    client = httpx.Client
    fail = True

    def handler(request):
        assert request.url.params["filter[isActive]"] == "true"
        if request.url.params["skip"] == "0":
            return httpx.Response(200, json=records)
        return httpx.Response(503 if fail else 200, json=[])

    with patch("app.services.shipment_service.httpx.Client",
               side_effect=lambda **kw: client(transport=httpx.MockTransport(handler), **kw)):
        with pytest.raises(ExternalServiceError):
            svc.import_catalog("admin")
        assert [p["sku"] for p in svc.catalog()] == ["OLD"]
        fail = False
        assert svc.import_catalog("admin") == 2
        assert [(p["name"], p["sku"]) for p in svc.catalog()] == [("Current monitor", "NEW"), ("Dock", "")]
        assert db.get(ShippingProduct, "retired").weight_lb == 12
        records[:] = [{"productId": "retired", "name": "Back", "sku": "NEW-SKU"}]
        assert svc.import_catalog("admin") == 1
        assert [(p["sku"], p["weight_lb"]) for p in svc.catalog()] == [("NEW-SKU", 12)]


@pytest.mark.parametrize("record, expected", [
    ({"categoryId": INTERNAL_CATEGORY_ID.upper()}, True),
    ({"category": {"categoryId": INTERNAL_CATEGORY_ID}}, True),
    ({"categoryName": " internal "}, True),
    ({"category": {"name": "Internal"}}, True),
    ({"category": "Internal"}, True),
    ({"categoryId": "other", "categoryName": "Internal"}, False),
    ({"categoryName": "Internal Storage"}, False),
    ({"name": "Internal drive", "sku": ""}, False),
    ({"categoryId": TESTING_CATEGORY_ID.upper()}, True),
    ({"category": {"id": TESTING_CATEGORY_ID}}, True),
    ({"categoryName": " Testing "}, True),
    ({"category": {"name": "TESTING"}}, True),
    ({"categoryId": "other", "categoryName": "Testing"}, False),
    ({"categoryName": "Testing Equipment"}, False),
    ({"name": "Testing cable", "sku": ""}, False),
])
def test_shipping_exclusions_use_category_only(record, expected):
    assert excluded_from_shipping_catalog(record) is expected


def test_refresh_hides_internal_and_testing_inventory_and_excludes_it_from_weight_matches(db, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "inflow_api_key", "test-only")
    db.add(ShippingProduct(product_id="staff", name="Staff laptop", sku="A", weight_lb=5, inflow_active=True))
    db.add(ShippingProduct(product_id="printer1", name="Brother Printer MFC-L2820DW",
                           weight_lb=12, inflow_active=True))
    db.add(ShippingProduct(product_id="printer2", name="Brother Printer MFC-L3780CDW", inflow_active=True))
    db.commit()
    records = [
        {"productId": "staff", "name": "Staff laptop", "sku": "A", "categoryId": INTERNAL_CATEGORY_ID},
        {"productId": "staff-dock", "name": "Dock", "categoryId": INTERNAL_CATEGORY_ID},
        {"productId": "staff-only", "name": "Cable", "sku": "B", "categoryId": INTERNAL_CATEGORY_ID},
        {"productId": "printer1", "name": "Brother Printer MFC-L2820DW", "categoryId": TESTING_CATEGORY_ID},
        {"productId": "printer2", "name": "Brother Printer MFC-L3780CDW", "category": {"name": "Testing"}},
        {"productId": "test-only", "name": "Lab printer", "sku": "C", "categoryId": TESTING_CATEGORY_ID},
        {"productId": "test-duplicate", "name": "Lab laptop", "sku": "A", "categoryId": TESTING_CATEGORY_ID},
        {"productId": "stock", "name": "Orderable laptop", "sku": "A", "categoryId": "computers"},
        {"productId": "no-sku", "name": "Orderable dock", "categoryId": "accessories"},
    ]
    client = httpx.Client

    def handler(request):
        return httpx.Response(200, json=records if request.url.params["skip"] == "0" else [])

    svc = ShipmentService(db)
    with patch("app.services.shipment_service.httpx.Client",
               side_effect=lambda **kw: client(transport=httpx.MockTransport(handler), **kw)):
        assert svc.import_catalog("admin") == 2
    assert {p["product_id"] for p in svc.catalog()} == {"stock", "no-sku"}
    assert db.get(ShippingProduct, "staff-dock") is None
    with pytest.raises(ConflictError):
        svc.save_weight("staff", ProductWeightUpdate(name="Staff laptop", weight_lb=10), "admin")
    content = b"SKU,Weight\nA,3\nB,2\nC,9\n"
    report = weight_import(db, content, "admin")
    assert report["ignored"] == 2
    assert [(r["inflow_name"], r["status"]) for r in report["rows"]] == [("Orderable laptop", "ready")]
    weight_import(db, content, "admin", preview_id=report["preview_id"], selected=[2])
    assert db.get(ShippingProduct, "stock").weight_lb == 3
    assert db.get(ShippingProduct, "staff").weight_lb == 5
    assert db.get(ShippingProduct, "printer1").weight_lb == 12
    assert not db.get(ShippingProduct, "printer2").inflow_active
