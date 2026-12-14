"""Exercise automatic, per-container shipping writes with fake inFlow and FedEx."""
from copy import deepcopy
from unittest.mock import patch

import httpx
import pytest

from app.models.order import Order
from app.models.print_job import PrintJob
from app.services.inflow_service import InflowService
from app.services.shipment_service import ShipmentService
from app.utils.exceptions import ConflictError, ValidationError
from test_shipments import box, carrier_reply, combined_plan, db, destination_orders, line, plan, service


def live(order, sales_id):
    order.inflow_sales_order_id = sales_id
    return {"shipLines": [], **deepcopy(order.inflow_data), "salesOrderId": sales_id, "customerId": "customer",
            "orderNumber": order.inflow_order_id, "source": "test", "timestamp": "1"}


@pytest.fixture
def remote(monkeypatch):
    orders = {}
    writes = []

    def write(self, payload):
        record = orders[payload["salesOrderId"]]
        assert payload["timestamp"] == record["timestamp"]
        writes.append(deepcopy(payload))
        record.update(deepcopy(payload), timestamp=str(int(record["timestamp"]) + 1))

    monkeypatch.setattr(InflowService, "get_order_by_id_sync", lambda self, key: deepcopy(orders[key]))
    monkeypatch.setattr(InflowService, "put_shipping_lines_sync", write)
    return orders, writes


def create(db, draft, environment="production", reply=None):
    svc = service(db)
    svc.carrier.environment = environment
    svc.carrier.create_shipment.return_value = reply or carrier_reply(len(draft.boxes))
    db.commit()
    saved = svc.save_draft("order-1", draft, "staff")
    svc.quote_rates("order-1", saved.revision, "staff")
    return svc, svc.create("order-1", saved.revision, "staff")


def rows(svc, shipment):
    return svc.serialize(shipment, svc.db)["inflow_orders"]


def test_sandbox_defaults_to_preview_and_rejects_mismatched_environment(db):
    with patch.object(InflowService, "get_order_by_id_sync") as read, patch.object(InflowService, "put_shipping_lines_sync") as write:
        svc, saved = create(db, plan(), environment="sandbox")
        preview = rows(svc, saved)[0]
        assert preview["status"] == "preview"
        assert preview["boxes"][0]["tracking"] == "tracking-0"
        assert preview["boxes"][0]["quantity"] == 2
        assert "sales_id" not in preview and "inflow_sync" not in svc.serialize(saved)["draft"]
        svc.carrier.environment = "production"
        with pytest.raises(ConflictError):
            svc.retry_inflow("order-1", saved.revision, "staff")
        read.assert_not_called()
        write.assert_not_called()
        assert not db.get(Order, "order-1").tracking_number


def test_dev_admin_confirms_new_labels_and_writes_after_the_print_queue_commits(db, remote):
    orders, writes = remote
    orders["sales"] = live(db.get(Order, "order-1"), "sales")
    carrier = service(db).carrier
    svc = ShipmentService(db, carrier, is_admin=True, allow_test_sync=True)
    db.commit()
    saved = svc.save_draft("order-1", plan(), "admin")
    svc.quote_rates("order-1", saved.revision, "admin")
    with pytest.raises(ConflictError):
        svc.create("order-1", saved.revision, "admin", confirmed_test_shipment_id="stale")
    carrier.create_shipment.assert_not_called()
    original = InflowService.put_shipping_lines_sync

    def verify_saved(self, payload):
        from sqlalchemy.orm import Session
        with Session(db.bind) as check:
            assert check.query(PrintJob).count() == 1
        original(self, payload)

    with patch.object(InflowService, "put_shipping_lines_sync", verify_saved):
        saved = svc.create("order-1", saved.revision, "admin", confirmed_test_shipment_id=saved.id)
    assert saved.environment == "sandbox" and rows(svc, saved)[0]["status"] == "synced"
    assert len(writes) == 1 and writes[0]["showShipping"]
    assert not db.get(Order, "order-1").tracking_number
    assert "inflow_sync" not in svc.serialize(saved, db)["draft"]


def test_historical_shipped_partial_order_syncs_six_of_nine_once_after_pick_unlock(db, remote):
    from datetime import datetime
    orders, writes = remote
    local = db.get(Order, "order-1")
    local.parent_order_id = "prior"
    local.inflow_data = {"lines": [line("laptop", 6)], "pickLines": [line("laptop", 6)]}
    orders["sales"] = {**live(local, "sales"), "lines": [line("laptop", 9)], "isPicking": True}
    boxes = [dict(box([{"product_id": "laptop", "quantity": count}]), name=name)
             for count, name in [(4, "Box 1"), (2, "Box 2")]]
    svc, saved = create(db, plan(boxes), environment="sandbox")
    local.status, local.shipping_workflow_status = "delivered", "shipped"
    saved.updated_at = datetime(2026, 12, 14, 12)
    db.commit()
    admin = ShipmentService(db, svc.carrier, is_admin=True, allow_test_sync=True)
    assert not admin.workspace(local.id)["eligible"]
    for caller, identifier in [(svc, saved.id), (admin, None), (admin, "wrong-id")]:
        with pytest.raises(ConflictError):
            caller.retry_inflow(local.id, saved.revision, "user", confirmed_test_shipment_id=identifier)
    assert not saved.draft.get("inflow_sync")

    def send():
        admin.retry_inflow(local.id, saved.revision, "admin", confirmed_test_shipment_id=saved.id)
        return admin.workspace(local.id)["shipment"]["inflow_orders"][0]

    assert "Picking is active" in send()["error"] and not writes
    orders["sales"]["isPicking"] = False
    assert send()["status"] == send()["status"] == "synced"
    assert len(writes) == 1 and svc.carrier.create_shipment.call_count == 1
    assert db.query(PrintJob).count() == 2 and local.status == "delivered"
    assert [int(p["quantity"]["standardQuantity"]) for p in writes[0]["packLines"]] == [4, 2]
    assert [p["trackingNumber"] for p in writes[0]["shipLines"]] == ["tracking-0", "tracking-1"]
    assert all(p["shippedDate"] == "2026-12-14T12:00:00Z" for p in writes[0]["shipLines"])
    assert "pickLines" not in writes[0] and "lines" not in writes[0]


@pytest.mark.parametrize("admin,checkout,host,origin,bypass,expected", [
    (True, True, "dev", "dev", False, True),
    (False, True, "dev", "dev", False, False),
    (True, False, "dev", "dev", False, False),
    (True, True, "main", "dev", False, False),
    (True, True, "dev", "main", False, False),
    (True, True, "dev", "dev", True, False),
])
def test_test_order_write_boundary(db, monkeypatch, admin, checkout, host, origin, bypass, expected):
    from flask import Flask
    from app.api.routes import shipments
    monkeypatch.setattr(shipments, "is_current_user_admin", lambda: admin)
    monkeypatch.setattr(shipments, "DEV_CHECKOUT", checkout)
    monkeypatch.setattr(shipments, "is_dev_auth_bypass_enabled", lambda: bypass)
    urls = {"dev": shipments.DEV_ORIGIN, "main": "https://techhub.pythonanywhere.com"}
    with Flask(__name__).test_request_context("/", base_url=urls[host], method="POST", json={},
                                              headers={"Origin": urls[origin]}):
        assert shipments.shipment_service(db).allow_test_sync is expected


def test_multiple_boxes_preserve_prior_shipments_serials_and_piece_sequence(db, remote):
    orders, writes = remote
    local = db.get(Order, "order-1")
    pick = line("laptop", 3)
    pick["quantity"]["serialNumbers"] = ["prior", "A", "B"]
    prior_pack = {"productId": "laptop", "containerNumber": "old",
                  "quantity": {"standardQuantity": "1", "serialNumbers": ["prior"]}}
    prior_ship = {"carrier": "TechHub", "containers": ["old"]}
    local.inflow_data = {**local.inflow_data, "pickLines": [pick], "packLines": [prior_pack], "shipLines": [prior_ship]}
    orders["sales"] = live(local, "sales")
    boxes = [{**box([{"product_id": "laptop", "quantity": 1, "serial_numbers": [sn]}]),
              "name": "Laptop " + sn, "use_as_box": True} for sn in ["B", "A"]]
    reply = carrier_reply(2)
    reply["output"]["transactionShipments"][0]["pieceResponses"].reverse()
    svc, saved = create(db, plan(boxes), reply=reply)
    assert saved.status == "created" and rows(svc, saved)[0]["status"] == "synced"
    assert db.query(PrintJob).count() == 2 and len(writes) == 1
    payload = writes[0]
    assert payload["showShipping"] and payload["shipLines"][0] == prior_ship
    assert payload["packLines"][0] == prior_pack
    for i, serial in enumerate(["B", "A"]):
        pack, ship = payload["packLines"][i + 1], payload["shipLines"][i + 1]
        assert ship["trackingNumber"] == f"tracking-{i}"
        assert ship["carrier"] == "FedEx" and ship["shippedDate"]
        assert ship["containers"] == [pack["containerNumber"]]
        assert pack["quantity"]["serialNumbers"] == [serial]
    assert local.status == "shipping" and not local.shipped_to_carrier_at
    assert local.carrier_name == "FedEx" and local.tracking_number == "tracking-0"
    svc.create(local.id, saved.revision, "staff")
    svc.retry_inflow(local.id, saved.revision, "staff")
    assert len(writes) == 1 and svc.carrier.create_shipment.call_count == 1


def test_combined_orders_share_only_boxes_with_their_own_units(db, remote):
    orders, writes = remote
    a, b = destination_orders(db)
    orders["a"] = live(a, "a")
    orders["b"] = live(b, "b")
    db.commit()
    draft = combined_plan(db)
    draft.boxes[0].items[0].quantity = 1
    draft.boxes.append(plan([box([{"order_id": a.id, "product_id": "laptop", "quantity": 1}])]).boxes[0])
    svc, saved = create(db, draft)
    assert len(writes) == 2
    assert [s["trackingNumber"] for s in orders["a"]["shipLines"]] == ["tracking-0", "tracking-1"]
    assert [s["trackingNumber"] for s in orders["b"]["shipLines"]] == ["tracking-0"]
    assert [len(row["boxes"]) for row in rows(svc, saved)] == [2, 1]
    assert len(orders["b"]["packLines"]) == 1


def test_split_leg_only_packs_its_picks(db, remote):
    orders, writes = remote
    local = db.get(Order, "order-1")
    local.parent_order_id = "parent"
    orders["sales"] = live(local, "sales")
    orders["sales"]["pickLines"].append(line("other", 5))
    svc, saved = create(db, plan())
    assert rows(svc, saved)[0]["status"] == "synced"
    assert [p["productId"] for p in writes[0]["packLines"]] == ["laptop"]
    assert len(local.inflow_data["pickLines"]) == 1
    assert local.inflow_data["shipLines"][0]["trackingNumber"] == "tracking-0"


def test_ambiguous_response_reconciles_without_rebuy_or_reprint(db, remote):
    orders, writes = remote
    orders["sales"] = live(db.get(Order, "order-1"), "sales")
    original = InflowService.put_shipping_lines_sync

    def timeout_after_write(self, payload):
        original(self, payload)
        raise httpx.ReadTimeout("private diagnostic")

    with patch.object(InflowService, "put_shipping_lines_sync", timeout_after_write):
        svc, saved = create(db, plan())
    assert saved.status == "created" and rows(svc, saved)[0]["status"] == "failed"
    assert "private diagnostic" not in str(rows(svc, saved))
    # A webhook can replace local picks before staff click retry.
    db.get(Order, "order-1").inflow_data = deepcopy(orders["sales"])
    db.commit()
    svc.retry_inflow("order-1", saved.revision, "staff")
    assert len(writes) == 1 and rows(svc, saved)[0]["status"] == "synced"
    assert db.query(PrintJob).count() == 1 and svc.carrier.create_shipment.call_count == 1


def test_retry_skips_the_confirmed_order_in_a_shared_box(db, remote):
    orders, writes = remote
    a, b = destination_orders(db)
    orders["a"] = live(a, "a")
    orders["b"] = live(b, "b")
    db.commit()
    original = InflowService.put_shipping_lines_sync

    def fail_second(self, payload):
        if payload["salesOrderId"] == "b":
            raise httpx.ConnectTimeout("offline")
        original(self, payload)

    with patch.object(InflowService, "put_shipping_lines_sync", fail_second):
        svc, saved = create(db, combined_plan(db))
    assert sorted(row["status"] for row in rows(svc, saved)) == ["failed", "synced"]
    svc.retry_inflow(a.id, saved.revision, "staff")
    assert all(row["status"] == "synced" for row in rows(svc, saved))
    assert [payload["salesOrderId"] for payload in writes] == ["a", "b"]
    assert db.query(PrintJob).count() == 1 and svc.carrier.create_shipment.call_count == 1


@pytest.mark.parametrize("change", [{"isCancelled": True}, {"pickLines": []}, {"timestamp": None},
                                    {"shipLines": [{"trackingNumber": "tracking-0", "containers": ["other"]}]}])
def test_live_conflict_leaves_labels_and_blocks_write(db, remote, change):
    orders, writes = remote
    orders["sales"] = {**live(db.get(Order, "order-1"), "sales"), **change}
    svc, saved = create(db, plan())
    assert not writes and saved.status == "created"
    assert rows(svc, saved)[0]["status"] == "failed"


def test_duplicate_serial_rejected_before_fedex(db):
    order = db.get(Order, "order-1")
    pick = line("laptop", 2)
    pick["quantity"]["serialNumbers"] = ["A", "B"]
    order.inflow_data = {**order.inflow_data, "pickLines": [pick]}
    db.commit()
    with pytest.raises(ValidationError, match="serial"):
        create(db, plan([box([{"product_id": "laptop", "quantity": 2, "serial_numbers": ["B", "B"]}])]))
