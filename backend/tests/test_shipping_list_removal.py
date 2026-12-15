"""Reversible Shipping-only removal leaves the operational order and labels intact."""
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from flask import Flask, g, request

from app.api.middleware import register_error_handlers
from app.api.routes.shipments import bp
from app.models.audit_log import SystemAuditLog
from app.models.order import Order
from app.models.print_job import PrintJob
from app.schemas.shipment import ShippingListChange
from app.utils.exceptions import ConflictError, ValidationError
from test_shipments import combined_plan, db, destination_orders, plan, service


def change(view, shipment=None, removed=True):
    return ShippingListChange(view=view, removed=removed, shipment_id=shipment and shipment.id,
                              expected_revision=shipment and shipment.revision, expected_status=shipment and shipment.status)


def test_admin_can_remove_empty_partial_and_labels_independently_and_restore(db):
    svc = service(db, is_admin=True)
    staff = service(db)
    saved = svc.save_draft("order-1", plan(), "packer")
    quoted = svc.quote_rates("order-1", saved.revision, "packer")
    shipment = svc.create("order-1", quoted.revision, "packer")
    order = db.get(Order, "order-1")
    order.inflow_order_id = "TH200-P"
    order.inflow_data = {}
    db.commit()
    assert staff.shipping_queue()["orders"][0]["products"] == []
    before = (shipment.packages, shipment.draft, shipment.revision, shipment.updated_at, order.updated_at,
              order.shipping_workflow_status, order.status, db.query(PrintJob).count())
    svc.change_list(order.id, change("ready", shipment), "admin")
    assert staff.shipping_queue()["orders"] == []
    assert svc.shipping_queue(removed=True)["orders"][0]["order_number"] == "TH200-P"
    assert staff.history()["total"] == 1
    svc.change_list(shipment.id, change("history", shipment), "admin")
    assert staff.history()["total"] == 0
    assert svc.history(search="TH200-P", removed=True)["total"] == 1
    svc.change_list(order.id, change("ready", shipment, False), "admin")
    assert len(staff.shipping_queue()["orders"]) == 1
    assert staff.history()["total"] == 0
    svc.change_list(shipment.id, change("history", shipment, False), "admin")
    assert staff.history()["total"] == 1
    assert svc.history(removed=True)["total"] == 0
    assert not order.hidden_from_ops and shipment.status == "created"
    assert before == (shipment.packages, shipment.draft, shipment.revision, shipment.updated_at, order.updated_at,
                      order.shipping_workflow_status, order.status, db.query(PrintJob).count())
    assert db.query(SystemAuditLog).filter_by(user_id="admin").count() == 4
    svc.carrier.create_shipment.assert_called_once()


def test_remove_one_member_and_history_does_not_release_or_remove_the_other_member(db):
    destination_orders(db)
    svc = service(db, is_admin=True)
    shipment = svc.save_draft("order-1", combined_plan(db), "packer")
    svc.change_list("order-2", change("ready", shipment), "admin")
    assert [row["id"] for row in svc.shipping_queue()["orders"]] == ["order-1"]
    svc.change_list(shipment.id, change("history", shipment), "admin")
    assert len(svc.history(removed=True)["shipments"][0]["orders"]) == 2
    assert svc.get("order-2").id == svc.get("order-1").id == shipment.id


def test_new_label_activity_reappears_after_draft_removed_from_history(db):
    svc = service(db, is_admin=True)
    saved = svc.save_draft("order-1", plan(), "packer")
    svc.change_list(saved.id, change("history", saved), "admin")
    assert svc.history()["total"] == 0
    quoted = svc.quote_rates("order-1", saved.revision, "packer")
    svc.create("order-1", quoted.revision, "packer")
    assert svc.history()["shipments"][0]["status"] == "created"


def test_permissions_and_stale_confirmation(db):
    svc = service(db, is_admin=True)
    staff = service(db)
    with pytest.raises(ValidationError):
        staff.change_list("order-1", change("ready"), "staff")
    with pytest.raises(ValidationError):
        staff.history(removed=True)
    with pytest.raises(ValidationError):
        staff.shipping_queue(removed=True)
    saved = svc.save_draft("order-1", plan(), "packer")
    old = change("history", saved)
    svc.quote_rates("order-1", saved.revision, "packer")
    with pytest.raises(ConflictError):
        svc.change_list(saved.id, old, "admin")
    with pytest.raises(ConflictError):
        svc.change_list("order-1", change("ready"), "admin")
    assert len(svc.shipping_queue()["orders"]) == svc.history()["total"] == 1


def test_shipping_list_routes_require_admin_for_remove_read_removed_and_restore(db):
    @contextmanager
    def session():
        yield db

    app = Flask(__name__)
    app.register_blueprint(bp)
    register_error_handlers(app)

    @app.before_request
    def identity():
        if request.headers.get("X-Test-User"):
            g.user_id = "person"
            g.user_email = "person@example.test"

    client = app.test_client()
    url = "/api/shipping/lists/order-1"
    body = change("ready").model_dump()
    headers = {"X-Test-User": "1"}
    assert client.post(url, json=body).status_code == 401
    with patch("app.api.routes.shipments.get_db", session), patch(
            "app.api.auth_middleware.is_current_user_admin", return_value=False) as role, patch(
            "app.api.routes.shipments.is_current_user_admin", role):
        for removed in (True, False):
            assert client.post(url, headers=headers, json={**body, "removed": removed}).status_code == 403
        for view in ("history", "queue"):
            assert client.get(f"/api/shipping/{view}?removed=1", headers=headers).status_code == 403
        role.return_value = True
        assert client.post(url, headers=headers, json={**body, "view": "orders"}).status_code == 400
        assert client.post(url, headers=headers, json=body).status_code == 200
        assert client.get("/api/shipping/queue", headers=headers).get_json()["orders"] == []
        assert len(client.get("/api/shipping/queue?removed=1", headers=headers).get_json()["orders"]) == 1
        assert client.post(url, headers=headers, json={**body, "removed": False}).status_code == 200
