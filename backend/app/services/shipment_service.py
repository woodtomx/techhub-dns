"""Packing validation, durable shipment creation, and label queue orchestration."""

import base64
import logging
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_UP

import httpx
from pydantic import ValidationError as SchemaError
from sqlalchemy import exists, literal, or_
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.models.audit_log import SystemAuditLog
from app.models.order import Order, OrderStatus, ShippingWorkflowStatus
from app.models.print_job import PrintJob, PrintJobStatus
from app.models.shipment import Shipment, ShippingProduct
from app.models.shipment_order import ShipmentOrder
from app.models.shipping_contact import ShippingContact
from app.models.system_setting import SystemSetting
from app.schemas.shipment import PackingDraft, ProductWeightUpdate, ShipmentRecipient, ShippingListChange
from app.services.audit_service import AuditService
from app.services.fedex_inflow import matches_fedex_site, prepare_sync, sync_created
from app.services.fedex_service import FedExRejected, FedExService, creation_failure, shipping_date
from app.services.inflow_categories import excluded_from_shipping_catalog
from app.services.inflow_service import InflowService
from app.services.shipping_destinations import mixed_locations, order_city, packing_location_key
from app.services.shipping_product_identity import plain_label, product_identity
from app.utils.exceptions import ConflictError, ExternalServiceError, NotFoundError, ValidationError
from app.utils.pdf_helpers import filter_picklines
from app.utils.timezone import to_utc_iso_z

logger = logging.getLogger(__name__)

def shipping_items(order: Order, products: dict | None = None) -> list[dict]:
    """Use only this leg's unshipped physical picks, never the full parent order."""
    data = order.inflow_data or {}
    details = {str(line.get("productId")): line for line in data.get("lines", []) if isinstance(line, dict)}
    items = {}
    for pick in filter_picklines(data, data.get("pickLines", [])):
        product_id = str(pick.get("productId") or "")
        detail = details.get(product_id, {})
        line = {**detail, **pick}
        # Pick lines can contain only a partial product object (for example, SKU).
        detail_product = detail.get("product") if isinstance(detail.get("product"), dict) else {}
        pick_product = pick.get("product") if isinstance(pick.get("product"), dict) else {}
        line["product"] = {**detail_product, **{key: value for key, value in pick_product.items() if value is not None and value != ""}}
        if not product_id or InflowService._is_service_line(line):
            continue
        quantity = Decimal(str((pick.get("quantity") or {}).get("standardQuantity", 0)))
        if quantity <= 0:
            continue
        if not quantity.is_finite() or quantity != int(quantity):
            raise ValidationError("Shipping requires whole-unit product quantities")
        identity = product_identity(product_id, line, (products or {}).get(product_id))
        item = items.setdefault(product_id, {
            "product_id": product_id,
            "name": identity.name,
            "sku": identity.sku,
            "quantity": 0,
        })
        item["quantity"] += int(quantity)
        serials = (pick.get("quantity") or {}).get("serialNumbers") or []
        if serials:
            item.setdefault("serial_numbers", []).extend(serials)
    return list(items.values())


def order_delivery_details(order: Order) -> dict:
    """Read original per-order delivery context separately from the shipment recipient."""
    data = order.inflow_data if isinstance(order.inflow_data, dict) else {}
    raw_address = data.get("shippingAddress")
    address = raw_address if isinstance(raw_address, dict) else {}
    raw_customer = data.get("customer")
    customer = raw_customer if isinstance(raw_customer, dict) else {}
    def text(value):
        return str(value).strip() if value is not None else ""
    return {
        "recipient_name": text(order.recipient_name or customer.get("name")),
        "location": text(order.delivery_location),
        "address": {"company": text(address.get("companyName")), "address1": text(address.get("address1")),
                    "address2": text(address.get("address2")), "city": text(address.get("city")),
                    "state": text(address.get("stateProvince") or address.get("state")),
                    "postal_code": text(address.get("postalCode")), "country": text(address.get("country"))},
    }


class ShipmentService:
    def __init__(self, db, carrier=None, *, is_admin=False):
        self.db = db
        self.carrier = carrier or FedExService()
        self.is_admin = is_admin

    def validate_recipient(self, draft: PackingDraft):
        if draft.manual_address_override:
            if not self.is_admin:
                raise ValidationError("Only an admin can use a one-off address override")
            return
        contact = self.db.get(ShippingContact, draft.contact_id) if draft.contact_id else None
        if contact is None:
            raise ValidationError("Select a saved FedEx address-book contact before shipping")
        try:
            expected = ShipmentRecipient.model_validate(contact.recipient).model_dump()
        except SchemaError as exc:
            raise ValidationError("The saved contact needs complete shipping details; ask an admin to update it or use a one-off override") from exc
        if expected != draft.recipient.model_dump():
            raise ValidationError("The recipient must match the saved contact. Reselect it, or ask an admin to use a one-off override")

    def order(self, order_id: str, *, ready=False) -> Order:
        order = self.db.get(Order, order_id)
        if not order or order.hidden_from_ops:
            raise NotFoundError("Order", order_id)
        if ready and (order.status != OrderStatus.SHIPPING.value or not order.qa_completed_at or order.qa_method != "Shipping"):
            raise ValidationError("Complete shipping QA before preparing a shipment")
        if ready and order.shipping_workflow_status == ShippingWorkflowStatus.SHIPPED.value:
            raise ValidationError("This order has already been handed to the carrier")
        return order

    def get(self, order_id: str) -> Shipment | None:
        return (self.db.query(Shipment).join(ShipmentOrder, ShipmentOrder.shipment_id == Shipment.id)
                .filter(ShipmentOrder.order_id == order_id).first()
                or self.db.query(Shipment).filter_by(order_id=order_id).first())

    def member_orders(self, order: Order, draft: PackingDraft) -> list[Order]:
        ids = draft.order_ids or [order.id]
        if len(ids) != len(set(ids)) or order.id not in ids:
            raise ValidationError("Select distinct orders including the primary order")
        orders = [self.order(order_id, ready=True) for order_id in sorted(ids)]
        if draft.location_override and not self.is_admin:
            raise ValidationError("Only an admin can override order locations")
        if mixed_locations(orders) and not draft.location_override:
            raise ValidationError("Different or missing order locations. Pack separately or ask an admin to override.")
        return orders

    def _list_filter(self, view, identifier, removed):
        if removed and not self.is_admin:
            raise ValidationError("Only admins can view removed shipping entries")
        # Match a single indexed key per row. Apply before counting or paging history.
        marker = exists().where(SystemSetting.key == literal(f"shipping.removed.{view}.") + identifier)
        return marker if removed else ~marker

    def change_list(self, item_id: str, change: ShippingListChange, actor: str) -> None:
        """Change only Shipping visibility. Keep all order, label and handoff data intact."""
        if not self.is_admin:
            raise ValidationError("Only admins can remove or restore shipping entries")
        if change.view == "ready":
            order = self.db.query(Order).filter_by(id=item_id).populate_existing().with_for_update().first()
            if not order:
                raise NotFoundError("Order", item_id)
            self.order(order.id, ready=True)
            item_id = order.id
            shipment = self.get(item_id)
        else:
            shipment = self.db.query(Shipment).filter_by(id=item_id).populate_existing().with_for_update().first()
            if not shipment:
                raise NotFoundError("Shipment", item_id)
            item_id = shipment.id
        actual = (shipment.id, shipment.revision, shipment.status) if shipment else (None, None, None)
        if actual != (change.shipment_id, change.expected_revision, change.expected_status):
            raise ConflictError("The shipment changed. Refresh Shipping and try again.")
        key = f"shipping.removed.{change.view}.{item_id}"
        marker = self.db.query(SystemSetting).filter_by(key=key).with_for_update().first()
        if bool(marker) == change.removed:
            raise ConflictError("This entry already changed. Refresh Shipping.")
        if change.removed:
            self.db.add(SystemSetting(key=key, value="true", updated_by=actor))
        else:
            self.db.delete(marker)
        action = "removed" if change.removed else "restored"
        AuditService(self.db).log_action(
            "order" if change.view == "ready" else "shipment", item_id,
            f"shipping_{change.view}_{action}", actor, user_role="admin",
            audit_metadata=change.model_dump(),
        )
        self.db.commit()

    def shipping_queue(self, *, removed: bool = False) -> dict:
        orders = self.db.query(Order).filter(
            Order.status == "shipping", Order.qa_completed_at.isnot(None),
            Order.qa_method == "Shipping", Order.hidden_from_ops.is_(False),
            self._list_filter("ready", Order.id, removed),
        ).order_by(Order.inflow_order_id).all()
        products = {product.product_id: product for product in self.db.query(ShippingProduct).all()}
        rows = []
        for order in orders:
            if order.shipping_workflow_status == ShippingWorkflowStatus.SHIPPED.value:
                continue
            shipment = self.get(order.id)
            rows.append({"id": order.id, "order_number": order.inflow_order_id, "recipient_name": order.recipient_name,
                "city": order_city(order), "address": (order.inflow_data or {}).get("shippingAddress") or {},
                "delivery_details": order_delivery_details(order),
                "packing_location": packing_location_key(order),
                "products": shipping_items(order, products), "shipment_id": shipment.id if shipment else None,
                "shipment_order_id": shipment.order_id if shipment else None,
                "shipment_status": shipment.status if shipment else None,
                "shipment_size": len(shipment.draft.get("order_ids") or [order.id]) if shipment else None,
                "shipment_revision": shipment.revision if shipment else None,
                "shipment_environment": shipment.environment if shipment else None,
                "can_handoff": bool(shipment and shipment.status == "created" and shipment.packages
                                    and matches_fedex_site(shipment, self.carrier.environment)
                                    and not shipment.draft.get("inflow_sync")),
                "shipping_workflow_status": order.shipping_workflow_status})
        # Keep former response keys for open browser tabs from before this deployment.
        # New clients use the flat orders list and choose a shipment recipient explicitly.
        return {"orders": rows, "cities": [], "unmatched": rows}

    def history(self, page: int = 1, search: str = "", *, removed: bool = False) -> dict:
        """Read saved shipments after orders leave the ready queue; never call a carrier."""
        if not 1 <= page <= 1_000_000 or len(search) > 100:
            raise ValidationError("Use a positive page number and search up to 100 characters")
        query = self.db.query(Shipment).filter(self._list_filter("history", Shipment.id, removed))
        term = search.strip()
        if term:
            matching_orders = self.db.query(Order.id).filter(Order.inflow_order_id.icontains(term, autoescape=True))
            matching_shipments = self.db.query(ShipmentOrder.shipment_id).filter(ShipmentOrder.order_id.in_(matching_orders))
            query = query.filter(or_(Shipment.order_id.in_(matching_orders), Shipment.id.in_(matching_shipments),
                                     Shipment.master_tracking_number.icontains(term, autoescape=True)))
        total = query.count()
        shipments = query.order_by(Shipment.created_at.desc(), Shipment.id.desc()).offset((page - 1) * 25).limit(25).all()
        memberships = {}
        if shipments:
            for row in self.db.query(ShipmentOrder).filter(ShipmentOrder.shipment_id.in_([s.id for s in shipments])).all():
                memberships.setdefault(row.shipment_id, []).append(row.order_id)
        ids_by_shipment = {s.id: list(dict.fromkeys([s.order_id, *memberships.get(s.id, [])])) for s in shipments}
        all_ids = {identifier for ids in ids_by_shipment.values() for identifier in ids}
        numbers = dict(self.db.query(Order.id, Order.inflow_order_id).filter(Order.id.in_(all_ids)).all()) if all_ids else {}
        rows = []
        for shipment in shipments:
            draft = shipment.draft or {}
            recipient = draft.get("recipient") or {}
            options = (draft.get("rate_quote") or {}).get("options") or []
            rate = options[0] if len(options) == 1 else {}
            rows.append({
                "id": shipment.id, "order_id": shipment.order_id, "revision": shipment.revision,
                "orders": [{"id": identifier, "order_number": numbers.get(identifier, identifier)} for identifier in ids_by_shipment[shipment.id]],
                "status": shipment.status, "environment": shipment.environment,
                "created_at": to_utc_iso_z(shipment.created_at), "updated_at": to_utc_iso_z(shipment.updated_at),
                "recipient_name": recipient.get("name", ""), "city": recipient.get("city", ""),
                "state": recipient.get("state", ""), "service_type": draft.get("service_type"),
                "estimated_cost": rate.get("amount"), "currency": rate.get("currency"),
                "package_count": len(shipment.packages or draft.get("computed_boxes") or draft.get("boxes") or []),
                "master_tracking_number": shipment.master_tracking_number,
            })
        return {"shipments": rows, "page": page, "page_size": 25, "total": total}

    def serialize(self, shipment: Shipment | None, db=None) -> dict | None:
        if not shipment:
            return None
        draft = dict(shipment.draft)
        draft.pop("approved_locations", None)
        error = shipment.last_error
        if shipment.status == "needs_review" and (error or "").startswith("FedEx outcome is uncertain."):
            error = "TechHub could not confirm this shipment. The original error details were not recorded."
        sync = draft.pop("inflow_sync", None)
        if not sync and shipment.status == "created" and db is not None:
            # Saved labels can preview the mapping without being recreated.
            sync = prepare_sync(db, shipment)
        quote = draft.get("rate_quote") or {}
        if quote.get("policy") not in {"cheapest_only", "admin_selected"}:
            draft.pop("rate_quote", None)
        elif not self.is_admin:
            draft["rate_quote"] = {k: v for k, v in quote.items() if k != "alternatives"}
        jobs = db.query(PrintJob).filter(PrintJob.file_path.like(f"fedex://{shipment.id}/%" )).all() if db is not None else []
        return {
            "id": shipment.id, "status": shipment.status, "revision": shipment.revision,
            "order_ids": ([row.order_id for row in db.query(ShipmentOrder).filter_by(shipment_id=shipment.id).all()] if db is not None else shipment.draft.get("order_ids")) or [shipment.order_id],
            "environment": shipment.environment, "draft": draft,
            "handoff_recorded": bool((sync or {}).get("handoff")),
            "inflow_orders": [{key: value for key, value in row.items() if key != "sales_id"}
                              for row in (sync or {}).get("orders", {}).values()],
            "master_tracking_number": shipment.master_tracking_number,
            "packages": [
                {**{k: v for k, v in package.items() if k != "encoded_label"}, "index": i,
                 "print_jobs": [{"id": job.id, "status": job.status, "last_error": job.last_error}
                                for job in jobs if job.file_path == f"fedex://{shipment.id}/{i}"]}
                for i, package in enumerate(shipment.packages or [])
            ],
            "last_error": error,
            "can_reopen": self.is_admin and not jobs and self._reopenable(shipment),
            "updated_at": to_utc_iso_z(shipment.updated_at),
        }

    def workspace(self, order_id: str, selected_ids: list[str] | None = None, contact_id: str | None = None) -> dict:
        order = self.order(order_id)
        existing = self.get(order_id)
        if existing:
            member_ids = [row.order_id for row in self.db.query(ShipmentOrder).filter_by(shipment_id=existing.id).all()] or [existing.order_id]
        else:
            member_ids = selected_ids or [order_id]
        if len(member_ids) > 50 or len(member_ids) != len(set(member_ids)) or order_id not in member_ids:
            raise ValidationError("Select up to 50 distinct orders including the primary order")
        members = [self.order(identifier) for identifier in member_ids]
        products = {p.product_id: p for p in self.db.query(ShippingProduct).all()}
        items = [{**item, "weight_lb": float(products[item["product_id"]].weight_lb)
                  if item["product_id"] in products and products[item["product_id"]].weight_lb is not None else None}
                 for member in members for item in [{**picked, "order_id": member.id, "order_number": member.inflow_order_id} for picked in shipping_items(member, products)]]
        address = (order.inflow_data or {}).get("shippingAddress") or {}
        customer = (order.inflow_data or {}).get("customer") or {}
        country = str(address.get("country") or "US").strip()
        if country.upper() in {"USA", "US", "UNITED STATES", "UNITED STATES OF AMERICA"}:
            country = "US"
        contact = self.db.get(ShippingContact, contact_id) if contact_id and not existing else None
        result = {
            "location_conflict": mixed_locations(members),
            "order_number": order.inflow_order_id, "order_status": order.status,
            "order_ids": member_ids, "orders": [{"id": member.id, "order_number": member.inflow_order_id,
                "delivery_details": order_delivery_details(member)} for member in members],
            "contact_id": contact_id if not existing else existing.draft.get("contact_id"),
            "shipping_workflow_status": order.shipping_workflow_status,
            "eligible": all(member.status == "shipping" and bool(member.qa_completed_at) and member.qa_method == "Shipping" and member.shipping_workflow_status != ShippingWorkflowStatus.SHIPPED.value for member in members),
            "items": items, "shipment": self.serialize(self.get(order_id), self.db),
            "config": {**self.carrier.config_status(), **({} if self.is_admin else {"missing": []})},
            "recipient": {
                "name": order.recipient_name or customer.get("name") or "",
                "company": address.get("companyName") or "",
                "phone": customer.get("phone") or "",
                "address1": address.get("address1") or "", "address2": address.get("address2") or "",
                "city": address.get("city") or "", "state": address.get("stateProvince") or address.get("state") or "",
                "postal_code": address.get("postalCode") or "", "country": country,
                "residential": False,
            },
        }
        if contact:
            result["recipient"] = contact.recipient
        return result

    def catalog(self, *, lock=False) -> list[dict]:
        """Only an active inFlow catalog refresh establishes membership."""
        query = self.db.query(ShippingProduct).filter(
            ShippingProduct.inflow_active.is_(True)).order_by(ShippingProduct.product_id)
        if lock:
            query = query.populate_existing().with_for_update()
        products = []
        for product in query.all():
            sku = plain_label(product.sku, 255)
            name = plain_label(product.name)
            if sku.casefold() == product.product_id.casefold():
                sku = ""
            if name.casefold() == product.product_id.casefold():
                name = ""
            products.append({
                "product_id": product.product_id,
                "name": name or sku or "Unnamed inFlow product",
                "sku": sku,
                "weight_lb": float(product.weight_lb) if product.weight_lb is not None else None,
                "updated_at": to_utc_iso_z(product.updated_at),
            })
        return sorted(products, key=lambda product: product["name"].casefold())

    def save_weight(self, product_id: str, update: ProductWeightUpdate, actor: str):
        if len(product_id) > 255 or not product_id.strip():
            raise ValidationError("Invalid product ID")
        product = self.db.get(ShippingProduct, product_id, with_for_update=True, populate_existing=True)
        if product is None or not product.inflow_active:
            raise ConflictError("Refresh the active inFlow catalog before editing this product.")
        # Names and SKUs belong to inFlow, including when the browser has an older copy.
        product.weight_lb = Decimal(str(update.weight_lb)).quantize(Decimal("0.001"), rounding=ROUND_UP)
        product.updated_by, product.updated_at = actor, datetime.utcnow()
        AuditService(self.db).log_action("shipping_product", product_id, "weight_updated", actor,
                                        new_value={"weight_lb": float(product.weight_lb)})
        self.db.commit()

    def import_catalog(self, actor: str) -> int:
        if not settings.inflow_api_key:
            raise ValidationError("Configure the inFlow integration before importing products")
        active = {}
        headers = {"Authorization": f"Bearer {settings.inflow_api_key}", "Accept": "application/json;version=2024-03-12"}
        # Validate every page before changing the currently visible catalog.
        try:
            with httpx.Client(timeout=45) as client:
                for skip in range(0, 100000, 100):
                    response = client.get(f"{settings.inflow_api_url.rstrip('/')}/{settings.inflow_company_id}/products",
                                          headers=headers, params={"count": 100, "skip": skip, "filter[isActive]": "true"})
                    response.raise_for_status()
                    batch = response.json()
                    if not isinstance(batch, list):
                        raise ValueError("Invalid inFlow catalog response")
                    if not batch:
                        break
                    for record in batch:
                        if not isinstance(record, dict):
                            raise ValueError("Invalid inFlow product")
                        if (record.get("isActive", True) is not True or excluded_from_shipping_catalog(record)
                                or InflowService._is_service_line(record)):
                            continue
                        product_id = str(record.get("productId") or "").strip()
                        if not product_id or len(product_id) > 255 or product_id in active:
                            raise ValueError("Missing or repeated inFlow product ID")
                        sku = plain_label(record.get("sku"), 255)
                        if sku.casefold() == product_id.casefold():
                            sku = ""
                        name = plain_label(record.get("name")) or plain_label(record.get("productName"))
                        active[product_id] = (name or sku or "Unnamed inFlow product", sku)
                else:
                    raise ValueError("inFlow catalog exceeded the import limit")
        except (httpx.HTTPError, ValueError) as exc:
            self.db.rollback()
            raise ExternalServiceError("Inflow", "catalog import") from exc

        # Keep historical product IDs and their weights available to existing orders.
        existing = self.db.query(ShippingProduct).order_by(ShippingProduct.product_id).populate_existing().with_for_update()
        saved = {p.product_id: p for p in existing.all()}
        for product_id, product in saved.items():
            product.inflow_active = product_id in active
        for product_id, (name, sku) in active.items():
            product = saved.get(product_id)
            if product is None:
                product = ShippingProduct(product_id=product_id, inflow_active=True, updated_by=actor)
                self.db.add(product)
            product.name, product.sku = name, sku
        count = len(active)
        AuditService(self.db).log_system_action("shipping_catalog_imported", user_id=actor, audit_metadata={"count": count})
        self.db.commit()
        return count

    def calculate(self, order: Order, draft: PackingDraft) -> list[dict]:
        self.validate_recipient(draft)
        members = self.member_orders(order, draft)
        available = {(member.id, item["product_id"]): item for member in members for item in shipping_items(member)}
        if not available:
            raise ValidationError("No unshipped physical items are available on this order part")
        assigned = Counter()
        packed_serials = {}
        weights = {p.product_id: p.weight_lb for p in self.db.query(ShippingProduct).filter(ShippingProduct.product_id.in_({key[1] for key in available})).all()}
        boxes = []
        for box in draft.boxes:
            if box.use_as_box and (len(box.items) != 1 or box.items[0].quantity != 1):
                raise ValidationError("Use as box requires exactly one product unit per package")
            total = Decimal("0")
            for item in box.items:
                item_order_id = item.order_id or (members[0].id if len(members) == 1 else None)
                key = (item_order_id, item.product_id)
                if key not in available:
                    raise ValidationError("A box contains an item that is not on this order part")
                if item.serial_numbers:
                    if len(item.serial_numbers) != item.quantity:
                        raise ValidationError("Assign one picked serial number to each serialized unit")
                    packed_serials.setdefault(key, []).extend(item.serial_numbers)
                weight = weights.get(item.product_id)
                if weight is None or weight <= 0:
                    raise ValidationError(f"Save a product weight for {available[key]['name']} before packing")
                total += weight * item.quantity
                assigned[key] += item.quantity
            shipping_weight = total.quantize(Decimal("0.001"), rounding=ROUND_UP)
            if shipping_weight <= 0 or shipping_weight > 150:
                raise ValidationError(f"{box.name}: FedEx packages must weigh more than 0 and at most 150 lb")
            computed = box.model_dump()
            for entry in computed["items"]:
                if entry["serial_numbers"] is None:
                    del entry["serial_numbers"]  # Retain the shape of previously reviewed boxes.
            boxes.append({**computed, "product_weight_lb": float(total), "shipping_weight_lb": float(shipping_weight)})
        if assigned != Counter({key: item["quantity"] for key, item in available.items()}):
            raise ValidationError("Assign every unshipped item exactly once; box quantities must match this order part")
        for key, item in available.items():
            expected = item.get("serial_numbers", [])
            actual = packed_serials.get(key, [])
            if (Counter(expected) != Counter(actual) or len(set(actual)) != len(actual)
                    or (expected and len(expected) != item["quantity"])):
                raise ValidationError("Picked serial numbers changed. Refresh and review the units in each box.")
        return boxes

    @staticmethod
    def draft_schema(shipment: Shipment, revision: int) -> PackingDraft:
        try:
            return PackingDraft.model_validate({**{key: value for key, value in shipment.draft.items() if key in PackingDraft.model_fields}, "expected_revision": revision})
        except SchemaError as exc:
            raise ValidationError("This packing plan uses an older format; save it again before getting prices") from exc

    def reviewed_boxes(self, order: Order, shipment: Shipment, revision: int) -> list[dict]:
        if shipment.revision != revision:
            raise ConflictError("Packing changed; reload and review it before continuing")
        draft = self.draft_schema(shipment, revision)
        boxes = self.calculate(order, draft)
        if draft.location_override and shipment.draft.get("approved_locations") != {
                key: packing_location_key(self.order(key)) for key in (draft.order_ids or [order.id])}:
            raise ValidationError("Order locations changed. Review and save the location override again.")
        if boxes != shipment.draft["computed_boxes"]:
            raise ConflictError("Product weights or order items changed; save and review packing again")
        return boxes

    def quote_rates(self, order_id: str, revision: int, actor: str) -> Shipment:
        order = self.order(order_id, ready=True)
        shipment = self.get(order_id)
        if not shipment or shipment.status not in {"draft", "rejected"} or shipment.revision != revision:
            raise ConflictError("Save the latest packing plan before getting prices")
        boxes = self.reviewed_boxes(order, shipment, revision)
        # End the read transaction before calling FedEx; the final CAS rejects stale quotes.
        draft = dict(shipment.draft)
        shipment_id = shipment.id
        self.db.commit()
        options = self.carrier.rates(draft, boxes)
        if not options:
            raise ValidationError("FedEx returned no eligible prices; refresh before creating the shipment")
        cheapest, *alternatives = sorted(options, key=lambda option: (Decimal(option["amount"]), option["service_type"]))
        now = datetime.utcnow()
        quote = {"options": [cheapest], "alternatives": alternatives, "policy": "cheapest_only", "quoted_at": to_utc_iso_z(now), "expires_at": to_utc_iso_z(now + timedelta(minutes=15)),
                 "ship_date": shipping_date(), "environment": self.carrier.environment}
        updated = self.db.query(Shipment).filter(Shipment.id == shipment_id, Shipment.revision == revision,
                                                Shipment.status.in_(("draft", "rejected"))).update({
            "draft": {**draft, "service_type": cheapest["service_type"], "rate_quote": quote},
            "revision": Shipment.revision + 1,
        }, synchronize_session=False)
        if not updated:
            self.db.rollback()
            raise ConflictError("Packing changed while prices loaded; reload and request new prices")
        AuditService(self.db).log_order_action(order_id, "fedex_rates_quoted", actor)
        self.db.commit()
        self.db.refresh(shipment)
        return shipment

    @staticmethod
    def checked_rate(shipment: Shipment) -> dict:
        quote = shipment.draft.get("rate_quote") or {}
        if quote and quote.get("policy") != "cheapest_only":
            raise ValidationError("Refresh FedEx prices to use the cheapest-only service policy")
        try:
            expires = datetime.fromisoformat(quote["expires_at"].replace("Z", "+00:00")).replace(tzinfo=None)
        except (KeyError, ValueError, AttributeError) as exc:
            raise ValidationError("Get FedEx prices before creating the shipment") from exc
        if expires <= datetime.utcnow() or quote.get("ship_date") != shipping_date():
            raise ValidationError("The FedEx price estimate expired; refresh prices before creating the shipment")
        options = quote.get("options", [])
        selected = options[0] if len(options) == 1 and options[0]["service_type"] == shipment.draft["service_type"] else None
        if selected is None:
            raise ValidationError("Refresh FedEx prices; only the cheapest quoted service can be used")
        return selected

    def save_draft(self, order_id: str, draft: PackingDraft, actor: str) -> Shipment:
        order = self.order(order_id, ready=True)
        ids = draft.order_ids or [order_id]
        self.db.query(Order).filter(Order.id.in_(ids)).order_by(Order.id).with_for_update().populate_existing().all()
        boxes = self.calculate(order, draft)
        data = {**draft.model_dump(exclude={"expected_revision"}), "computed_boxes": boxes}
        if draft.location_override:
            data["approved_locations"] = {key: packing_location_key(self.order(key)) for key in ids}
        shipment = self.get(order_id)
        if shipment is None:
            if draft.expected_revision != 0:
                raise ConflictError("Packing changed; reload before saving")
            # Do not reuse a revision accepted by an old tab before a draft was released.
            released = self.db.query(SystemAuditLog).filter(
                SystemAuditLog.entity_type == "order", SystemAuditLog.entity_id.in_(ids),
                SystemAuditLog.action == "shipping_packing_released",
            ).all()
            revision = max([int((entry.audit_metadata or {}).get("revision", 0)) for entry in released], default=0) + 1
            shipment = Shipment(order_id=order_id, environment=self.carrier.environment, draft=data, created_by=actor, revision=revision)
            self.db.add(shipment)
            try:
                self.db.flush()
            except IntegrityError as exc:
                self.db.rollback()
                raise ConflictError("Another user saved packing; reload before saving") from exc
        else:
            if shipment.order_id not in ids:
                raise ValidationError("The primary order must remain in this shipment")
            updated = self.db.query(Shipment).filter(
                Shipment.id == shipment.id, Shipment.revision == draft.expected_revision,
                Shipment.status.in_(("draft", "rejected")),
            ).update({"draft": data, "revision": Shipment.revision + 1, "status": "draft", "last_error": None}, synchronize_session=False)
            if not updated:
                raise ConflictError("Packing changed or a shipment was already submitted; reload")
        reservations = self.db.query(ShipmentOrder).filter(ShipmentOrder.order_id.in_(ids)).all()
        if any(row.shipment_id != shipment.id for row in reservations):
            self.db.rollback()
            raise ConflictError("An order is already assigned to another shipment")
        # Legacy rows are also checked until their association backfill is applied.
        if self.db.query(Shipment).filter(Shipment.order_id.in_(ids), Shipment.id != shipment.id).first():
            self.db.rollback()
            raise ConflictError("An order is already assigned to another shipment")
        for row in self.db.query(ShipmentOrder).filter_by(shipment_id=shipment.id).all():
            if row.order_id not in ids:
                self.db.delete(row)
        reserved = {row.order_id for row in reservations}
        for identifier in ids:
            if identifier not in reserved:
                self.db.add(ShipmentOrder(order_id=identifier, shipment_id=shipment.id))
        try:
            self.db.flush()
        except IntegrityError as exc:
            self.db.rollback()
            raise ConflictError("Another user reserved an order; reload the shipping queue") from exc
        AuditService(self.db).log_order_action(order_id, "shipping_packing_saved", actor,
            audit_metadata={"contact_id": draft.contact_id, "manual_address_override": draft.manual_address_override,
                            "location_override": draft.location_override, "order_ids": ids})
        self.db.commit()
        self.db.refresh(shipment)
        return shipment

    def release_draft(self, order_id: str, shipment_id: str, revision: int, actor: str) -> list[str]:
        """Release only an uncreated draft; retain its packing snapshot in the order audit."""
        self.order(order_id)
        shipment = self.get(order_id)
        if not shipment or shipment.id != shipment_id or shipment.revision != revision:
            raise ConflictError("Packing changed; reload before clearing the packing plan")
        if (shipment.status not in {"draft", "rejected"} or shipment.carrier_response is not None
                or shipment.packages or shipment.master_tracking_number
                or self.db.query(PrintJob).filter(PrintJob.file_path.like(f"fedex://{shipment.id}/%" )).first()):
            raise ConflictError("This shipment may already have been created. Its orders cannot be released here")
        members = [row.order_id for row in self.db.query(ShipmentOrder).filter_by(shipment_id=shipment.id).all()]
        order_ids = list(dict.fromkeys([shipment.order_id, *members]))
        snapshot = {"shipment_id": shipment.id, "revision": shipment.revision,
                    "status": shipment.status, "packing": shipment.draft, "last_error": shipment.last_error}
        # Claim within this transaction before deleting reservations. The same revision
        # check protects create/save/rates, preventing a race with carrier submission.
        claimed = self.db.query(Shipment).filter(
            Shipment.id == shipment_id, Shipment.revision == revision,
            Shipment.status.in_(("draft", "rejected")),
        ).update({"status": "releasing", "revision": Shipment.revision + 1}, synchronize_session=False)
        if not claimed:
            raise ConflictError("Packing changed or shipment creation started; reload")
        self.db.query(SystemSetting).filter_by(key=f"shipping.removed.history.{shipment_id}").delete()
        self.db.query(ShipmentOrder).filter_by(shipment_id=shipment_id).delete(synchronize_session=False)
        self.db.delete(shipment)
        for identifier in order_ids:
            AuditService(self.db).log_order_action(identifier, "shipping_packing_released", actor,
                old_value=snapshot if identifier == shipment.order_id else None,
                audit_metadata={"shipment_id": shipment_id, "revision": revision, "order_ids": order_ids})
        self.db.commit()
        return order_ids

    def _reopenable(self, shipment: Shipment) -> bool:
        # A saved response may contain usable tracking, even if PDF extraction failed.
        return (shipment.status == "needs_review" and matches_fedex_site(shipment, self.carrier.environment)
                and shipment.carrier_response is None and not shipment.packages
                and not shipment.master_tracking_number and not shipment.draft.get("inflow_sync"))

    def reopen(self, order_id: str, shipment_id: str, revision: int, actor: str, *,
               confirmed_no_shipment: bool = False) -> Shipment:
        """Return an unresolved request to packing without contacting FedEx or inFlow."""
        if not self.is_admin:
            raise ValidationError("Only an admin can reopen a shipment")
        shipment = self.get(order_id)
        if not shipment or shipment.id != shipment_id or shipment.revision != revision:
            raise ConflictError("Shipment changed. Refresh before reopening.")
        if (not self._reopenable(shipment) or
                self.db.query(PrintJob).filter(PrintJob.file_path.like(f"fedex://{shipment.id}/%")).first()):
            raise ConflictError("This shipment cannot be reopened. Check the saved shipment and tracking.")
        if shipment.environment == "production" and confirmed_no_shipment is not True:
            raise ValidationError("Confirm with FedEx that no shipment was created before reopening.")
        members = [row.order_id for row in self.db.query(ShipmentOrder).filter_by(shipment_id=shipment.id)]
        ids = sorted({shipment.order_id, *members})
        if set(ids) != set(shipment.draft.get("order_ids") or [shipment.order_id]):
            raise ConflictError("The orders in this shipment have changed.")
        for member in ids:
            self.order(member, ready=True)
        draft = dict(shipment.draft)
        draft.pop("rate_quote", None)
        # Same revision guard as create. Old tabs cannot replay the previous quote.
        updated = self.db.query(Shipment).filter(
            Shipment.id == shipment_id, Shipment.status == "needs_review", Shipment.revision == revision,
            Shipment.environment == self.carrier.environment,
        ).update({"status": "draft", "draft": draft, "last_error": None,
                  "revision": Shipment.revision + 1}, synchronize_session=False)
        if not updated:
            raise ConflictError("Shipment changed. Refresh before reopening.")
        for member in ids:
            AuditService(self.db).log_order_action(member, "fedex_packing_reopened", actor,
                audit_metadata={"shipment_id": shipment_id, "revision": revision, "order_ids": ids,
                                "environment": shipment.environment, "last_error": shipment.last_error,
                                "confirmed_no_shipment": confirmed_no_shipment})
        self.db.commit()
        self.db.refresh(shipment)
        return shipment

    def create(self, order_id: str, revision: int, actor: str, *, confirm_high_shipping_cost: bool = False,
               confirmed_production_shipment_id: str | None = None, service_override: str | None = None) -> Shipment:
        if service_override is not None and not self.is_admin:
            raise ValidationError("Only an admin can override the FedEx service")
        order = self.order(order_id, ready=True)
        shipment = self.get(order_id)
        if shipment is None:
            raise ValidationError("Save and review the packing plan first")
        if shipment.environment and shipment.environment != self.carrier.environment:
            raise ConflictError("This shipment belongs to another FedEx environment.")
        if shipment.status == "processing_response":
            return self.finalize(shipment, actor)
        if shipment.status not in {"draft", "rejected"}:
            return shipment  # Browser retries never create a duplicate shipment.
        boxes = self.reviewed_boxes(order, shipment, revision)
        default = self.checked_rate(shipment)
        original = shipment.draft
        quote = original["rate_quote"]
        rate = default
        if service_override is not None:
            rate = next((option for option in quote.get("alternatives", [])
                         if option["service_type"] == service_override), None)
            if rate is None:
                raise ValidationError("Service not in the current FedEx quote. Refresh prices and select again.")
        if quote.get("environment") != self.carrier.environment:
            raise ConflictError("Get a new quote from the current FedEx environment.")
        if self.carrier.environment == "production" and confirmed_production_shipment_id != shipment.id:
            raise ValidationError("Confirm this live FedEx shipment before creating labels.")
        if Decimal(rate["amount"]) > Decimal("100") and not confirm_high_shipping_cost:
            raise ValidationError(f"Shipping costs ${rate['amount']}. Are you sure?", field="confirm_high_shipping_cost", details={"confirmation_required": True, "amount": rate["amount"], "currency": rate["currency"]})
        # Commit only the rate used for the label, alongside the exact carrier request.
        selected_quote = {k: v for k, v in quote.items() if k != "alternatives"}
        if service_override is not None:
            selected_quote.update(policy="admin_selected", options=[rate])
        selected = {**original, "service_type": rate["service_type"], "rate_quote": selected_quote}
        payload = self.carrier.build_request(selected, boxes, self.order(shipment.order_id).inflow_order_id)
        # Atomic compare-and-set works even where SELECT FOR UPDATE is unavailable.
        updated = self.db.query(Shipment).filter(Shipment.id == shipment.id, Shipment.revision == revision,
                                                Shipment.status.in_(("draft", "rejected"))).update({
            "status": "creating", "draft": selected, "revision": Shipment.revision + 1, "request_payload": payload,
            "environment": self.carrier.environment, "last_error": None,
        }, synchronize_session=False)
        if not updated:
            raise ConflictError("Packing changed or creation has already started; reload")
        # Removing a packing plan from history must never conceal new label activity.
        self.db.query(SystemSetting).filter_by(key=f"shipping.removed.history.{shipment.id}").delete()
        AuditService(self.db).log_order_action(order_id, "fedex_creation_started", actor,
            audit_metadata={"shipment_id": shipment.id, "environment": self.carrier.environment,
                            "service_type": rate["service_type"], "default_service": default["service_type"],
                            "service_override": service_override is not None, "shipping_estimate": rate["amount"],
                            "high_cost_confirmed": confirm_high_shipping_cost,
                            "order_ids": original.get("order_ids") or [order_id]})
        self.db.commit()  # Durable before sending; don't hold an SQL transaction over HTTP.
        self.db.refresh(shipment)
        try:
            response = self.carrier.create_shipment(payload, shipment.id)
        except FedExRejected as exc:
            # A retry starts at the default rate and requires fresh admin authorization.
            shipment.draft = original
            shipment.status, shipment.last_error = "rejected", str(exc)
            self.db.commit()
            return shipment
        except Exception as exc:
            # Includes timeouts: FedEx may have created it. Never auto-resubmit.
            shipment.status = "needs_review"
            shipment.last_error = creation_failure(exc)
            logger.warning("FedEx shipment %s (%s) %s", shipment.id, type(exc).__name__, shipment.last_error)
            AuditService(self.db).log_order_action(order_id, "fedex_confirmation_failed", actor,
                audit_metadata={"shipment_id": shipment.id, "revision": shipment.revision,
                                "reason": shipment.last_error, "environment": shipment.environment})
            self.db.commit()
            return shipment
        shipment.carrier_response = response
        shipment.status = "processing_response"
        self.db.commit()  # Keep tracking and label data even if later processing fails.
        return self.finalize(shipment, actor)

    def finalize(self, shipment: Shipment, actor: str) -> Shipment:
        # Lock the saved response for local processing. This transaction contains
        # no network calls, and rolls back to processing_response if interrupted.
        claimed = self.db.query(Shipment).filter(
            Shipment.id == shipment.id, Shipment.status == "processing_response"
        ).update({"status": "finalizing"}, synchronize_session=False)
        if not claimed:
            self.db.refresh(shipment)
            return shipment
        try:
            tracking, packages = self.carrier.extract_packages(shipment.carrier_response, shipment.draft["computed_boxes"])
        except (ValueError, KeyError, TypeError):
            shipment.status = "needs_review"
            shipment.last_error = "FedEx responded, but complete PDF labels could not be read. The response is saved; reconcile it before resubmitting."
            self.db.commit()
            return shipment
        shipment.master_tracking_number, shipment.packages = tracking, packages
        shipment.status, shipment.last_error = "created", None
        self.db.flush()
        for index in range(len(packages)):
            self.queue_label(shipment, index, actor, automatic=True)
        for member_id in shipment.draft.get("order_ids") or [shipment.order_id]:
            AuditService(self.db).log_order_action(member_id, "fedex_shipment_created", actor,
                audit_metadata={"shipment_id": shipment.id, "tracking": tracking, "environment": shipment.environment,
                                "order_ids": shipment.draft.get("order_ids") or [shipment.order_id]})
        self.db.commit()
        return shipment

    def handoff(self, order_id, shipment_id, revision, order_ids, actor):
        """Commit one physical handoff, then update inFlow from the saved boxes."""
        from app.services.order_service import OrderService

        shipment = self.db.query(Shipment).filter_by(id=shipment_id).populate_existing().with_for_update().first()
        if not shipment or shipment.status != "created" or shipment.revision != revision or not shipment.packages:
            raise ConflictError("Refresh Shipping and review the saved labels first.")
        if not matches_fedex_site(shipment, self.carrier.environment):
            raise ConflictError("Open the site that created these FedEx labels to confirm handoff.")
        ids = shipment.draft.get("order_ids") or [shipment.order_id]
        if order_id not in ids or sorted(ids) != sorted(order_ids) or len(set(ids)) != len(ids):
            raise ConflictError("Review every order in this shipment before handoff.")
        if shipment.draft.get("inflow_sync"):
            raise ConflictError("This shipment already has an inFlow record. Check shipment history.")
        members = self.db.query(Order).filter(Order.id.in_(ids)).order_by(Order.id).populate_existing().with_for_update().all()
        if len(members) != len(ids):
            raise ConflictError("Missing shipment members. Review the shipment.")
        for member in members:
            self.order(member.id, ready=True)
            if self.get(member.id) is not shipment:
                raise ConflictError("Packing changed. Review the shipment.")
        state = prepare_sync(self.db, shipment, handoff=True)
        if any(row["status"] != "pending" for row in state["orders"].values()):
            raise ValidationError("Review the inFlow sales order links, picked quantities and saved boxes before handoff.")
        claimed = self.db.query(Shipment).filter_by(id=shipment.id, revision=revision, status="created").update(
            {"draft": {**shipment.draft, "inflow_sync": state}, "revision": revision + 1}, synchronize_session=False)
        if not claimed:
            raise ConflictError("Shipment changed. Check history before continuing.")
        orders = OrderService(self.db)
        for member in members:
            orders.transition_shipping_workflow(
                member.id, ShippingWorkflowStatus.SHIPPED, carrier_name="FedEx",
                tracking_number=state["orders"][member.id]["boxes"][0]["tracking"],
                updated_by=actor, fedex_batch=True)
        self.db.commit()
        for member in members:
            orders._cleanup_order_documents(member)
        self.db.refresh(shipment)
        try:
            return sync_created(self.db, shipment, actor, carrier_environment=self.carrier.environment)
        except Exception as exc:
            self.db.rollback()
            self.db.refresh(shipment)
            logger.warning("Handoff saved. Review inFlow for shipment %s (%s)", shipment.id, type(exc).__name__)
            return shipment

    def retry_inflow(self, order_id: str, revision: int, actor: str) -> Shipment:
        self.order(order_id)
        shipment = self.get(order_id)
        if not shipment or shipment.revision != revision:
            raise ConflictError("Shipment changed. Refresh before retrying inFlow.")
        return sync_created(self.db, shipment, actor, carrier_environment=self.carrier.environment)

    def queue_label(self, shipment: Shipment, index: int, actor: str, *, automatic=False) -> PrintJob:
        if shipment.environment != self.carrier.environment:
            raise ConflictError("Open the original FedEx environment to print this label.")
        if shipment.status != "created" or index < 0 or index >= len(shipment.packages or []):
            raise ValidationError("A saved FedEx label is required for printing")
        path = f"fedex://{shipment.id}/{index}"
        if not automatic:
            # Serialize concurrent reprint requests on the shipment row.
            self.db.query(Shipment).filter_by(id=shipment.id).with_for_update().first()
        existing = self.db.query(PrintJob).filter(PrintJob.file_path == path, PrintJob.status.in_(("pending", "claimed"))).first()
        if existing:
            return existing
        job = PrintJob(order_id=shipment.order_id, document_type="shipping_label", status=PrintJobStatus.PENDING,
                       trigger_source="automatic" if automatic else "manual", requested_by=actor, file_path=path)
        self.db.add(job)
        self.db.flush()
        AuditService(self.db).log_order_action(shipment.order_id, "shipping_label_print_queued", actor,
                                               audit_metadata={"print_job_id": job.id, "box": index + 1})
        return job

    def label(self, shipment_id: str, index: int, *, original: bool = False) -> bytes:
        shipment = self.db.get(Shipment, shipment_id)
        if not shipment or shipment.environment != self.carrier.environment or shipment.status != "created" or index < 0 or index >= len(shipment.packages or []):
            raise NotFoundError("Shipping label")
        content = base64.b64decode(shipment.packages[index]["encoded_label"], validate=True)
        if original:
            return content
        try:
            from app.services.shipping_labels import printable_label_pdf
        except ImportError as exc:
            raise ValidationError("Install the updated backend requirements to prepare 4 x 6 labels; the carrier original remains available") from exc
        return printable_label_pdf(content)
