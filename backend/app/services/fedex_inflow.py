"""Map saved FedEx pieces to inFlow pack and ship lines independently of printing."""
import logging
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from uuid import NAMESPACE_URL, uuid5

from app.models.order import Order
from app.models.shipment import Shipment
from app.services.audit_service import AuditService
from app.services.inflow_service import InflowService
from app.utils.exceptions import ConflictError
from app.utils.pdf_helpers import filter_picklines

logger = logging.getLogger(__name__)
REVIEW = "Review inFlow picks, existing shipments and tracking before retrying."
UNCONFIRMED = "Could not confirm the inFlow update. Retry inFlow only. The FedEx labels are saved."


class ReviewRequired(Exception):
    """An order or its saved packages cannot safely be reconciled."""


def _require(condition):
    if not condition:
        raise ReviewRequired(REVIEW)


def prepare_sync(db, shipment, *, handoff=False):
    """Store the routing and date with the labels before starting any external work."""
    ids = shipment.draft.get("order_ids") or [shipment.order_id]
    orders = {o.id: o for o in db.query(Order).filter(Order.id.in_(ids)).all()}
    entries = {}
    for key in ids:
        order = orders.get(key)
        entries[key] = {
            "sales_id": order.inflow_sales_order_id if order else None,
            "number": order.inflow_order_id if order else key,
            "status": "pending" if handoff else "preview",
            "boxes": [],
        }
    seen = set()
    try:
        _require(shipment.packages and len(ids) == len(set(ids)) and shipment.order_id in ids)
        for index, package in enumerate(shipment.packages, 1):
            tracking = str(package.get("tracking_number") or "").strip()
            _require(tracking and tracking not in seen)
            seen.add(tracking)
            grouped = Counter()
            for item in package["items"]:
                owner = item.get("order_id") or (ids[0] if len(ids) == 1 else None)
                _require(owner in entries and type(item["quantity"]) is int and item["quantity"] > 0)
                grouped[owner] += item["quantity"]
            _require(grouped)
            for owner, count in grouped.items():
                entries[owner]["boxes"].append({
                    "sequence": index, "name": package["name"], "quantity": count,
                    "container": f"FEDEX-{tracking}", "tracking": tracking,
                })
        _require(all(entry["boxes"] for entry in entries.values()))
    except (ReviewRequired, KeyError, TypeError, AttributeError):
        for entry in entries.values():
            entry.update(status="blocked", error="Review missing or ambiguous FedEx package assignments.")
    state = {"date": datetime.utcnow().replace(microsecond=0).isoformat() + "Z", "orders": entries}
    if handoff:
        state["handoff"] = True
        # Freeze each leg's data before a webhook can replace the local picks. These
        # payloads stay server-side and are never regenerated on retry.
        state["plans"] = {}
        groups = defaultdict(list)
        for owner, row in entries.items():
            if row["status"] == "pending":
                groups[row["sales_id"]].append(owner)
        for sales_id, owners in groups.items():
            try:
                _require(sales_id)
                snapshots = {key: orders[key].inflow_data or {} for key in owners}
                by_leg, ships = _lines(shipment.id, shipment.packages, state["date"], sales_id, snapshots)
                state["plans"][sales_id] = {"packs": by_leg, "ships": ships}
            except (ReviewRequired, ValueError, TypeError, AttributeError, KeyError, ArithmeticError):
                for owner in owners:
                    entries[owner].update(status="blocked", error="Review the saved picks and inFlow sales order link.")
    return state


def _pack_signature(line):
    qty = line["quantity"]
    return (line["productId"], line["containerNumber"], Decimal(str(qty["standardQuantity"])),
            tuple(sorted(qty.get("serialNumbers") or [])), line.get("lotId"))


def _confirmed(order, packs, ships):
    """An ambiguous PUT can succeed remotely. Check IDs, contents and tracking before retrying."""
    expected_containers = {s["containers"][0] for s in ships}
    expected_tracking = {s["trackingNumber"] for s in ships}
    ship_ids = {s["salesOrderShipLineId"] for s in ships}
    pack_ids = {p["salesOrderPackLineId"] for p in packs}
    actual_ships = [s for s in order.get("shipLines", [])
                    if s.get("salesOrderShipLineId") in ship_ids or s.get("trackingNumber") in expected_tracking
                    or expected_containers.intersection(s.get("containers") or [])]
    actual_packs = [p for p in order.get("packLines", [])
                    if p.get("salesOrderPackLineId") in pack_ids or p.get("containerNumber") in expected_containers]
    if not actual_ships and not actual_packs:
        return False
    _require(order.get("showShipping") is True)
    def ship_signature(s):
        return (s.get("salesOrderShipLineId"), s.get("carrier"), tuple(s.get("containers") or ()),
                s.get("trackingNumber"), bool(s.get("shippedDate")))
    _require(Counter(map(ship_signature, actual_ships)) == Counter(map(ship_signature, ships)))
    _require(Counter((p.get("salesOrderPackLineId"), _pack_signature(p)) for p in actual_packs)
             == Counter((p["salesOrderPackLineId"], _pack_signature(p)) for p in packs))
    return True


def _remaining(snapshot):
    return {str(p["productId"]): p for p in filter_picklines(snapshot, snapshot.get("pickLines") or [])
            if InflowService._is_pick_required_line(p)}


def _validate_picks(packs, remaining, *, exact):
    counts = Counter()
    serials = defaultdict(list)
    for pack in packs:
        key = pack["productId"]
        counts[key] += int(pack["quantity"]["standardQuantity"])
        serials[key].extend(pack["quantity"].get("serialNumbers") or [])
    for key, count in counts.items():
        _require(key in remaining)
        qty = remaining[key]["quantity"]
        available = Decimal(str(qty["standardQuantity"]))
        _require(available == count if exact else available >= count)
        picked = set(qty.get("serialNumbers") or [])
        if picked or serials[key]:
            _require(len(serials[key]) == len(set(serials[key])) == count and set(serials[key]) <= picked)


def _lines(shipment_id, packages, date, sales_id, snapshots):
    """Each original sales order gets only the boxes that contain its own items."""
    def identifier(*parts):
        return str(uuid5(NAMESPACE_URL, f"techhub/fedex/{shipment_id}/{sales_id}/" + "/".join(map(str, parts))))

    picks = {key: _remaining(snapshot) for key, snapshot in snapshots.items()}
    by_leg = defaultdict(list)
    ships = []
    for index, package in enumerate(packages, 1):
        tracking = str(package["tracking_number"]).strip()
        container = f"FEDEX-{tracking}"
        used = False
        for position, item in enumerate(package["items"]):
            owner = item.get("order_id") or next(iter(snapshots))
            if owner not in snapshots:
                continue
            pid = item["product_id"]
            source = picks[owner].get(pid)
            _require(source is not None)
            qty = InflowService._normalize_pack_quantity(source, item["quantity"])
            qty["serialNumbers"] = item.get("serial_numbers") or []
            by_leg[owner].append({
                "salesOrderPackLineId": identifier("pack", index, position),
                "productId": pid, "description": source.get("description"), "quantity": qty,
                "containerNumber": container,
                **({"lotId": source["lotId"]} if source.get("lotId") else {}),
            })
            used = True
        if used:
            ships.append({"salesOrderShipLineId": identifier("ship", index), "carrier": "FedEx",
                          "containers": [container], "shippedDate": date, "trackingNumber": tracking})
    _require(ships and set(by_leg) == set(snapshots))
    for owner, lines in by_leg.items():
        _validate_picks(lines, picks[owner], exact=True)
    return by_leg, ships


def _send(inflow, sales_id, by_leg, ships):
    packs = [p for lines in by_leg.values() for p in lines]
    live = inflow.get_order_by_id_sync(sales_id)
    _require(live and live.get("salesOrderId") == sales_id and not live.get("isCancelled"))
    if _confirmed(live, packs, ships):
        return
    if live.get("isPicking"):
        raise ReviewRequired("Picking is active in inFlow. Verify the picked quantities, end the picking session in inFlow, then retry here.")
    _require(live.get("customerId") and live.get("timestamp"))
    _validate_picks(packs, _remaining(live), exact=False)
    # The pick helper aggregates by product. Never guess which lot was put in a box.
    for pack in packs:
        lots = {p.get("lotId") for p in live["pickLines"] if p.get("productId") == pack["productId"]}
        _require(lots == {pack.get("lotId")})
    payload = {key: live[key] for key in ("salesOrderId", "customerId", "timestamp")}
    payload["source"] = live.get("source") or "TechHub"
    payload.update(showShipping=True, packLines=live.get("packLines", []) + packs,
                   shipLines=live.get("shipLines", []) + ships)
    inflow.put_shipping_lines_sync(payload)
    confirmed = inflow.get_order_by_id_sync(sales_id)
    _require(confirmed and confirmed.get("salesOrderId") == sales_id and _confirmed(confirmed, packs, ships))


def matches_fedex_site(shipment: Shipment, carrier_environment: str) -> bool:
    """Both sites write to inFlow. Each site can use only its own FedEx labels."""
    return carrier_environment in {"sandbox", "production"} and shipment.environment == carrier_environment


def sync_created(db, shipment, actor, *, carrier_environment):
    """Retry only unfinished sales orders. Never submit to FedEx or print here."""
    state = shipment.draft.get("inflow_sync")
    if (shipment.status != "created" or not matches_fedex_site(shipment, carrier_environment)
            or not state or not state.get("handoff") or not state.get("plans")):
        raise ConflictError("Only a confirmed handoff from this FedEx environment can update inFlow.")
    groups = defaultdict(list)
    for owner, row in state["orders"].items():
        if row["status"] in {"pending", "failed"}:
            groups[row["sales_id"]].append(owner)
    shipment_id = shipment.id
    inflow = InflowService()
    for sales_id, owners in groups.items():
        try:
            plan = state["plans"][sales_id]
            by_leg, ships = plan["packs"], plan["ships"]
            for key in owners:
                order = db.get(Order, key)
                _require(order and order.inflow_sales_order_id == sales_id and not order.hidden_from_ops
                         and order.qa_method == "Shipping" and order.qa_completed_at)
            db.commit()  # Do not hold a database transaction while contacting inFlow.
            _send(inflow, sales_id, by_leg, ships)
            error = None
        except ReviewRequired as exc:
            error = str(exc)
        except Exception as exc:
            db.rollback()
            logger.warning("FedEx inFlow sync could not be confirmed for shipment %s (%s)",
                           shipment_id, type(exc).__name__)
            error = UNCONFIRMED

        current = db.query(Shipment).filter_by(id=shipment_id).populate_existing().with_for_update().one()
        latest = deepcopy(current.draft["inflow_sync"])
        for owner in owners:
            row = latest["orders"][owner]
            if row["status"] == "synced":
                continue
            row.update(status="failed" if error else "synced", error=error)
            if not error:
                local = db.query(Order).filter_by(id=owner).populate_existing().with_for_update().one()
                local.carrier_name = "FedEx"
                local.tracking_number = row["boxes"][0]["tracking"]
                if local.parent_order_id or local.remainder_order_id or local.has_remainder:
                    snapshot = dict(local.inflow_data or {})
                    containers = {line["containerNumber"] for line in by_leg[owner]}
                    for field, lines, id_field in [
                        ("packLines", by_leg[owner], "salesOrderPackLineId"),
                        ("shipLines", [s for s in ships if s["containers"][0] in containers], "salesOrderShipLineId"),
                    ]:
                        existing = snapshot.get(field) or []
                        known = {line.get(id_field) for line in existing}
                        snapshot[field] = existing + [line for line in lines if line[id_field] not in known]
                    local.inflow_data = snapshot
            AuditService(db).log_order_action(owner, "fedex_inflow_" + row["status"], actor,
                audit_metadata={"shipment_id": shipment_id, "box_count": len(row["boxes"]), "environment": shipment.environment})
        current.draft = {**current.draft, "inflow_sync": latest}
        db.commit()
    db.refresh(shipment)
    return shipment
