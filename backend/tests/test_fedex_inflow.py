"""Exercise automatic, per-container shipping writes with fake inFlow and FedEx."""
from copy import deepcopy
from unittest.mock import patch

import httpx
import pytest

from app.models.order import Order
from app.models.print_job import PrintJob
from app.services.inflow_service import InflowService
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


def create(db, draft, environment="production", reply=None, *, handoff=True):
    svc = service(db)
    svc.carrier.environment = environment
    svc.carrier.create_shipment.return_value = reply or carrier_reply(len(draft.boxes))
    db.commit()
    saved = svc.save_draft("order-1", draft, "staff")
    svc.quote_rates("order-1", saved.revision, "staff")
    saved = svc.create("order-1", saved.revision, "staff", confirmed_production_shipment_id=saved.id if environment == "production" else None)
    if handoff:
        saved = svc.handoff("order-1", saved.id, saved.revision, saved.draft.get("order_ids") or ["order-1"], "staff")
    return svc, saved


def rows(svc, shipment):
    return svc.serialize(shipment, svc.db)["inflow_orders"]


def test_sandbox_defaults_to_preview_and_rejects_mismatched_environment(db):
    with patch.object(InflowService, "get_order_by_id_sync") as read, patch.object(InflowService, "put_shipping_lines_sync") as write:
        svc, saved = create(db, plan(), environment="sandbox", handoff=False)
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


@pytest.mark.parametrize("status", ["pending", "failed", "synced"])
def test_old_sandbox_updates_are_read_only_even_for_admins(db, remote, status):
    orders, writes = remote
    orders["sales"] = live(db.get(Order, "order-1"), "sales")
    svc, saved = create(db, plan(), environment="sandbox", handoff=False)
    svc.is_admin = True
    row = {**rows(svc, saved)[0], "sales_id": "sales", "status": status}
    saved.draft = {**saved.draft, "inflow_sync": {"orders": {"order-1": row}, "plans": {"sales": {}}}}
    db.commit()
    with patch.object(InflowService, "get_order_by_id_sync") as read:
        view = svc.workspace("order-1")
        assert view["shipment"]["inflow_orders"][0]["status"] == status
        assert "inflow_sync" not in view["shipment"]["draft"]
        assert "can_sync_test_orders" not in view
        with pytest.raises(ConflictError, match="confirmed handoff"):
            svc.retry_inflow("order-1", saved.revision, "admin")
        read.assert_not_called()
    assert not writes and db.query(PrintJob).count() == 1


def test_stale_test_sync_requests_are_rejected():
    from pydantic import ValidationError as SchemaError
    from app.schemas.shipment import ShipmentCreate, ShipmentCreationRequest
    for schema in (ShipmentCreate, ShipmentCreationRequest):
        with pytest.raises(SchemaError, match="confirmed_test_shipment_id"):
            schema.model_validate({"expected_revision": 1, "confirmed_test_shipment_id": "legacy"})


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_multiple_boxes_preserve_prior_shipments_serials_and_piece_sequence(db, remote, environment):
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
    svc, saved = create(db, plan(boxes), reply=reply, environment=environment)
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
    assert local.status == "delivered" and local.shipped_to_carrier_at
    assert local.carrier_name == "FedEx" and local.tracking_number == "tracking-0"
    assert saved.draft["inflow_sync"]["handoff"]
    svc.retry_inflow(local.id, saved.revision, "staff")
    assert len(writes) == 1 and svc.carrier.create_shipment.call_count == 1


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_combined_orders_share_only_boxes_with_their_own_units(db, remote, environment):
    orders, writes = remote
    a, b = destination_orders(db)
    orders["a"] = live(a, "a")
    orders["b"] = live(b, "b")
    db.commit()
    draft = combined_plan(db)
    draft.boxes[0].items[0].quantity = 1
    draft.boxes.append(plan([box([{"order_id": a.id, "product_id": "laptop", "quantity": 1}])]).boxes[0])
    svc, saved = create(db, draft, environment=environment)
    assert len(writes) == 2
    assert [s["trackingNumber"] for s in orders["a"]["shipLines"]] == ["tracking-0", "tracking-1"]
    assert [s["trackingNumber"] for s in orders["b"]["shipLines"]] == ["tracking-0"]
    assert [len(row["boxes"]) for row in rows(svc, saved)] == [2, 1]
    assert len(orders["b"]["packLines"]) == 1


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_split_leg_only_packs_its_picks(db, remote, environment):
    orders, writes = remote
    local = db.get(Order, "order-1")
    local.parent_order_id = "parent"
    orders["sales"] = live(local, "sales")
    orders["sales"]["pickLines"].append(line("other", 5))
    svc, saved = create(db, plan(), environment=environment)
    assert rows(svc, saved)[0]["status"] == "synced"
    assert [p["productId"] for p in writes[0]["packLines"]] == ["laptop"]
    assert len(local.inflow_data["pickLines"]) == 1
    assert local.inflow_data["shipLines"][0]["trackingNumber"] == "tracking-0"


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_ambiguous_response_reconciles_without_rebuy_or_reprint(db, remote, environment):
    orders, writes = remote
    orders["sales"] = live(db.get(Order, "order-1"), "sales")
    original = InflowService.put_shipping_lines_sync

    def timeout_after_write(self, payload):
        original(self, payload)
        raise httpx.ReadTimeout("private diagnostic")

    with patch.object(InflowService, "put_shipping_lines_sync", timeout_after_write):
        svc, saved = create(db, plan(), environment=environment)
    assert saved.status == "created" and rows(svc, saved)[0]["status"] == "failed"
    assert "private diagnostic" not in str(rows(svc, saved))
    # A webhook can replace local picks before staff click retry.
    db.get(Order, "order-1").inflow_data = deepcopy(orders["sales"])
    db.commit()
    svc.retry_inflow("order-1", saved.revision, "staff")
    assert len(writes) == 1 and rows(svc, saved)[0]["status"] == "synced"
    assert db.query(PrintJob).count() == 1 and svc.carrier.create_shipment.call_count == 1


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_retry_skips_the_confirmed_order_in_a_shared_box(db, remote, environment):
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
        svc, saved = create(db, combined_plan(db), environment=environment)
    assert sorted(row["status"] for row in rows(svc, saved)) == ["failed", "synced"]
    svc.retry_inflow(a.id, saved.revision, "staff")
    assert all(row["status"] == "synced" for row in rows(svc, saved))
    assert [payload["salesOrderId"] for payload in writes] == ["a", "b"]
    assert db.query(PrintJob).count() == 1 and svc.carrier.create_shipment.call_count == 1


@pytest.mark.parametrize("change", [{"isCancelled": True}, {"isPicking": True}, {"pickLines": []}, {"timestamp": None},
                                    {"shipLines": [{"trackingNumber": "tracking-0", "containers": ["other"]}]}])
@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_live_conflict_leaves_labels_and_blocks_write(db, remote, environment, change):
    orders, writes = remote
    orders["sales"] = {**live(db.get(Order, "order-1"), "sales"), **change}
    svc, saved = create(db, plan(), environment=environment)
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


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_only_handoff_updates_inflow_and_never_reprints(db, remote, environment):
    orders, writes = remote
    orders["sales"] = live(db.get(Order, "order-1"), "sales")
    svc, saved = create(db, plan(), handoff=False, environment=environment)
    rev = saved.revision
    assert saved.status == "created" and not writes
    assert svc.shipping_queue()["orders"][0]["can_handoff"] is True
    assert rows(svc, saved)[0]["status"] == "preview"
    with pytest.raises(ConflictError):
        svc.retry_inflow("order-1", rev, "staff")
    svc.queue_label(saved, 0, "staff")
    assert not writes
    svc.handoff("order-1", saved.id, rev, ["order-1"], "staff")
    assert len(writes) == 1
    assert svc.shipping_queue()["orders"] == []
    assert writes[0]["showShipping"] and writes[0]["shipLines"][0]["trackingNumber"] == "tracking-0"
    with pytest.raises(ConflictError):
        svc.handoff("order-1", saved.id, rev, ["order-1"], "staff")
    svc.retry_inflow("order-1", saved.revision, "staff")
    assert len(writes) == 1 and db.query(PrintJob).count() == 1


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_batch_requires_review_of_every_order(db, remote, environment):
    orders, writes = remote
    a, b = destination_orders(db)
    orders["a"], orders["b"] = live(a, "a"), live(b, "b")
    svc, saved = create(db, combined_plan(db), handoff=False, environment=environment)
    with pytest.raises(ConflictError):
        svc.handoff(a.id, saved.id, saved.revision, [a.id], "staff")
    assert a.status == b.status == "shipping" and not writes
    svc.handoff(b.id, saved.id, saved.revision, [a.id, b.id], "staff")
    assert a.status == b.status == "delivered" and len(writes) == 2


@pytest.mark.parametrize("source,other", [("sandbox", "production"), ("production", "sandbox"), ("invalid", "invalid")])
def test_handoff_stays_on_the_label_site(db, remote, source, other):
    orders, writes = remote
    order = db.get(Order, "order-1")
    orders["sales"] = live(order, "sales")
    svc, shipment = create(db, plan(), environment=source, handoff=False)
    svc.carrier.environment = other
    assert svc.shipping_queue()["orders"][0]["can_handoff"] is False
    with pytest.raises(ConflictError, match="site that created"):
        svc.handoff(order.id, shipment.id, shipment.revision, [order.id], "staff")
    assert order.status == "shipping" and not writes


def test_saved_sandbox_label_reopens_and_retries_after_picking_ends(db, remote):
    orders, writes = remote
    order = db.get(Order, "order-1")
    orders["sales"] = {**live(order, "sales"), "isPicking": True}
    _, shipment = create(db, plan(), environment="sandbox", handoff=False)
    # A different request opens a shipment saved before this release.
    svc = service(db)
    result = svc.handoff(order.id, shipment.id, shipment.revision, [order.id], "staff")
    assert not writes and svc.serialize(result)["handoff_recorded"]
    assert "Picking is active" in rows(svc, result)[0]["error"]
    orders["sales"]["isPicking"] = False
    svc.carrier.environment = "production"
    with pytest.raises(ConflictError):
        svc.retry_inflow(order.id, result.revision, "staff")
    assert not writes
    svc.carrier.environment = "sandbox"
    svc.retry_inflow(order.id, result.revision, "staff")
    assert rows(svc, result)[0]["status"] == "synced"
    assert len(writes) == 1 and db.query(PrintJob).count() == 1
    svc.carrier.create_shipment.assert_not_called()
