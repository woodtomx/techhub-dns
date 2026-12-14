"""Exercise repeatable weight imports without an external catalog or shipping service."""
import io
import json
from decimal import Decimal

import pytest
from flask import Flask, g, request
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api import auth_middleware
from app.api.middleware import register_error_handlers
from app.api.routes import shipments
from app.database import Base
from app.models import Order
from app.models.audit_log import SystemAuditLog
from app.models.shipment import ShippingProduct
from app.services.shipping_weights import MAX_WEIGHT_BYTES, parse_weights
from app.utils.exceptions import ValidationError

URL = "/api/shipping/products/weights/"
CSV = (b"\xef\xbb\xbfItem,ID,Type,SKU,Name,Weight\r\n"
       b'Product,other,physical, 001-a ,"Cable, long",1.25\r\n'
       b'Image,,,,,\r\n'
       b'Product,one,physical,B,Mouse,2\r\n'
       b'Product,three,physical,C,New item,3\r\n')


@pytest.fixture
def server(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'weights.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, autoflush=False)
    monkeypatch.setattr(shipments, "get_db", factory)
    monkeypatch.setattr(auth_middleware, "is_current_user_admin", lambda: g.user_id == "admin")
    app = Flask(__name__)
    app.register_blueprint(shipments.bp)
    register_error_handlers(app)

    @app.before_request
    def user():
        g.user_id = request.headers.get("Test-Role", "admin")

    with factory() as db:
        db.add_all([ShippingProduct(product_id="one", sku="001-A", name="inFlow cable", inflow_active=True),
                    ShippingProduct(product_id="other", sku="B", name="Mouse", weight_lb=9,
                                    updated_by="staff", inflow_active=True)])
        db.commit()
    with app.test_client() as client:
        yield client, factory
    engine.dispose()


def preview(client, content=CSV):
    response = client.post(URL + "preview", data={"file": (io.BytesIO(content), "products.csv")})
    assert response.status_code == 200
    return response.json


def apply(client, report, selected, content=CSV):
    return client.post(URL + "apply", data={"file": (io.BytesIO(content), "products.csv"),
                       "preview_id": report["preview_id"], "rows": json.dumps(selected)})


def test_repeat_full_export_then_add_new_inflow_product(server):
    client, factory = server
    report = preview(client)
    assert report["images"] == 1
    assert [r["status"] for r in report["rows"]] == ["ready", "kept"]
    assert report["rows"][0]["inflow_name"] == "inFlow cable"
    assert report["rows"][1]["saved_lb"] == 9
    assert report["ignored"] == 1
    with factory() as db:
        assert db.get(ShippingProduct, "one").weight_lb is None
    assert apply(client, report, [2]).json == {"imported": 1}
    assert apply(client, report, [2]).status_code == 409
    changed = CSV.replace(b"1.25", b"8")
    for content in (CSV, changed):
        second = preview(client, content)
        assert [r["status"] for r in second["rows"]] == ["kept", "kept"]
        assert apply(client, second, [2], content).status_code == 400
    with factory() as db:
        db.add(ShippingProduct(product_id="new", sku="C", name="New product", inflow_active=True))
        db.commit()
    latest = preview(client, changed)
    assert [r["row"] for r in latest["rows"] if r["status"] == "ready"] == [5]
    assert apply(client, latest, [5], changed).json == {"imported": 1}
    with factory() as db:
        first = db.get(ShippingProduct, "one")
        assert (first.weight_lb, first.name, first.sku) == (Decimal("1.250"), "inFlow cable", "001-A")
        assert db.get(ShippingProduct, "other").updated_by == "staff"
        assert db.get(ShippingProduct, "other").weight_lb == 9
        assert db.get(ShippingProduct, "new").weight_lb == 3
        assert db.query(SystemAuditLog).filter_by(action="weight_updated", user_id="admin").count() == 2


def test_ignore_orders_and_retired_products_and_preserve_partial_selection(server):
    client, factory = server
    with factory() as db:
        db.add(Order(inflow_order_id="order", status="shipping", inflow_data={"lines": [
            {"productId": "order-only", "product": {"sku": "C", "name": "Cable"}}]}))
        db.add(ShippingProduct(product_id="retired", sku="001-A", name="Retired", weight_lb=12))
        db.commit()
    before = preview(client)
    assert [r["row"] for r in before["rows"]] == [2, 4]
    assert apply(client, before, [5]).status_code == 400
    with factory() as db:
        db.add(ShippingProduct(product_id="active", sku="C", name="New cable", inflow_active=True))
        db.commit()
    report = preview(client)
    for selection in ([2, 4], [2, 2], [True], [], ["2"], [99], [2, 3]):
        assert apply(client, report, selection).status_code == 400
    assert apply(client, report, [2], CSV.replace(b"1.25", b"9")).status_code == 409
    assert apply(client, report, [5]).json == {"imported": 1}
    fresh = preview(client)
    with factory() as db:
        assert db.get(ShippingProduct, "active").weight_lb == 3
        assert db.get(ShippingProduct, "order-only") is None
        assert db.get(ShippingProduct, "retired").weight_lb == 12
        first = db.get(ShippingProduct, "one")
        assert first.weight_lb is None
        first.weight_lb = 15
        db.commit()
    assert apply(client, fresh, [2]).status_code == 409
    with factory() as db:
        assert db.get(ShippingProduct, "one").weight_lb == 15


def test_duplicate_skus_and_id_or_name_only_never_match(server):
    client, factory = server
    with factory() as db:
        db.add(ShippingProduct(product_id="duplicate", sku="001-a", name="Duplicate", inflow_active=True))
        db.add(ShippingProduct(product_id="new", sku="C", name="New cable", inflow_active=True))
        db.commit()
    data = b"SKU,Weight (lb),Name\n001-A,1,X\nC,2,Y\nc,3,Y\n1-A,4,inFlow cable\none,1,X\n"
    report = preview(client, data)
    assert [r["reason"] for r in report["rows"]] == [
        "Multiple active inFlow products", "Duplicate SKU in CSV", "Duplicate SKU in CSV",
    ]
    assert report["ignored"] == 2


def test_retired_after_preview_cannot_be_written_or_recreated(server):
    client, factory = server
    report = preview(client)
    with factory() as db:
        db.get(ShippingProduct, "one").inflow_active = False
        db.commit()
    assert apply(client, report, [2]).status_code == 409
    with factory() as db:
        assert db.get(ShippingProduct, "one").weight_lb is None


def test_variant_keeps_its_sku_and_shares_the_parent_unit_weight():
    data = (b"Item,SKU,Weight,Name,Type\nProduct,A,1,Laptop,physical\nVariant,A-1,,Small,\n"
            b"Variant,A-2,.2531,Large,\nProduct,D,1,Key,digital\nProduct,T,2,Laptop Template,\n"
            b"Product,,3,Cable,\nProduct,X,0,X,\nProduct,Y,NaN,Y,\nProduct,Z,151,Z,\n")
    rows, _ = parse_weights(data)
    assert [r["weight_lb"] for r in rows if not r["reason"]] == [1, 1, 1]
    assert rows[1]["sku"] == "A-1" and rows[1]["parent_sku"] == "A"
    assert rows[2]["name"] == "Large"


def test_variant_families_use_original_groups_and_skip_ineligible_parents():
    data = (b"Item,SKU,Weight,Name,Type\nVariant,orphan,,, \n"
            b"Product,base,1.2341,Drive,physical\nImage,,,,\nVariant,one,,,\n"
            b"Product,b,0,Software,physical\nVariant,two,,,\n"
            b"Product,d,5,Download,digital\nVariant,three,,,\n"
            b"Product,t,1,Test product,physical\nVariant,four,,Normal,\n"
            b"Product,new,2,Cable,physical\nVariant,five,,,\nVariant,,,,\n")
    rows, images = parse_weights(data)
    assert images == 1
    assert [(r["sku"], r["name"], r["weight_lb"]) for r in rows if not r["reason"]] == [
        ("base", "Drive", 1.235), ("one", "Drive", 1.235), ("new", "Cable", 2), ("five", "Cable", 2)]
    assert rows[0]["reason"] == "Variant has no parent product"
    assert rows[-1]["reason"] == "Missing or invalid SKU"


def test_import_variants_without_catalog_parent_preserves_saved_and_ignores_retired(server):
    client, factory = server
    data = (b"Item,SKU,Weight,Name\nProduct,BASE,.50,Portable SSD\nVariant,001-A,,\n"
            b"Variant,B,,\nVariant,RETIRED,,\nVariant,C,,\n")
    with factory() as db:
        db.add(ShippingProduct(product_id="third", sku="C", name="4TB", inflow_active=True))
        db.add(ShippingProduct(product_id="old", sku="RETIRED", name="Old"))
        db.commit()
    report = preview(client, data)
    assert report["ignored"] == 2
    assert [(r["sku"], r["status"], r["weight_lb"]) for r in report["rows"]] == [
        ("001-A", "ready", .5), ("B", "kept", .5), ("C", "ready", .5)]
    assert apply(client, report, [3, 6], data).json == {"imported": 2}
    assert all(row["status"] == "kept" for row in preview(client, data)["rows"])
    with factory() as db:
        assert db.get(ShippingProduct, "one").weight_lb == Decimal(".5")
        assert db.get(ShippingProduct, "third").weight_lb == Decimal(".5")
        assert db.get(ShippingProduct, "other").weight_lb == 9
        assert db.get(ShippingProduct, "old").weight_lb is None
        assert db.query(ShippingProduct).filter_by(sku="BASE").first() is None


@pytest.mark.parametrize("data", [b"", b"SKU,Weight,Weight\nA,1,2", b"SKU,kg\nA,1", b"SKU,Weight\nA",
                                  b"SKU,Weight\n\xff,2", b"x" * (MAX_WEIGHT_BYTES + 1)])
def test_malformed_csv(data):
    with pytest.raises(ValidationError):
        parse_weights(data)


@pytest.mark.parametrize("action", ["preview", "apply"])
def test_admin_only(server, action):
    client, _ = server
    for role, status in [("", 401), ("user", 403)]:
        assert client.post(URL + action, headers={"Test-Role": role}).status_code == status
    assert client.post(URL + action).status_code == 400
