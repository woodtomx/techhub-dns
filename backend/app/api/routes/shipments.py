"""Authenticated packing, product weights, and FedEx shipping."""

import json
from io import BytesIO

from flask import Blueprint, g, jsonify, request, send_file
from pydantic import ValidationError as SchemaError

from app.api.auth_middleware import is_current_user_admin, is_dev_auth_bypass_enabled, require_admin, require_auth
from app.database import get_db
from app.services.shipping_environment import LIVE_HOST, production_checkout, shipping_site_matches
from app.schemas.shipment import PackingDraft, PackingRelease, ProductWeightUpdate, ShipmentCreate, ShipmentCreationRequest, ShipmentHandoff, ShipmentReopen, ShippingListChange
from app.services.shipment_service import ShipmentService
from app.services.shipping_contacts import MAX_CSV_BYTES, import_fedex_contacts, saved_fedex_contacts
from app.services.shipping_weights import MAX_WEIGHT_BYTES, weight_import
from app.utils.exceptions import ValidationError

bp = Blueprint("shipments", __name__, url_prefix="/api/shipping")


@bp.before_request
def check_shipping_deployment():
    live_host = request.host.lower() in {LIVE_HOST, f"{LIVE_HOST}:443"}
    if not shipping_site_matches():
        return jsonify(error="FEDEX_ENVIRONMENT does not match this site. Check the backend settings."), 403
    if live_host != production_checkout() or (live_host and is_dev_auth_bypass_enabled()):
        return jsonify(error="Shipping deployment mismatch. Check the web startup directory."), 403
    if live_host and request.method != "GET" and request.headers.get("Origin") != f"https://{LIVE_HOST}":
        return jsonify(error="Open Shipping directly on the production site."), 403


def parse(schema):
    try:
        return schema.model_validate(request.get_json(silent=True))
    except SchemaError as exc:
        errors = [{"field": ".".join(map(str, error["loc"])), "message": error["msg"]} for error in exc.errors()]
        first = errors[0]
        raise ValidationError(f"{first['field'] or 'Shipment'}: {first['message']}", details={"errors": errors}) from exc


def actor():
    return str(getattr(g, "user_email", None) or g.user_id)


@bp.get("/products")
@require_auth
def products():
    with get_db() as db:
        return jsonify({"products": ShipmentService(db).catalog()})


@bp.put("/products/<product_id>")
@require_admin
def save_product(product_id):
    update = parse(ProductWeightUpdate)
    with get_db() as db:
        ShipmentService(db).save_weight(product_id, update, actor())
        return jsonify({"success": True})


@bp.post("/products/import")
@require_admin
def import_products():
    with get_db() as db:
        return jsonify({"imported": ShipmentService(db).import_catalog(actor())})


@bp.post("/products/weights/preview")
@bp.post("/products/weights/apply", defaults={"apply": True})
@require_admin
def import_weights(apply=False):
    uploaded = request.files.get("file")
    if not uploaded:
        raise ValidationError("Choose a product weights CSV.")
    preview_id, selected = None, None
    if apply:
        preview_id = request.form.get("preview_id", "")
        try:
            selected = json.loads(request.form.get("rows", ""))
        except ValueError as exc:
            raise ValidationError("Select products from the preview.") from exc
    with get_db() as db:
        return jsonify(weight_import(db, uploaded.stream.read(MAX_WEIGHT_BYTES + 1), actor(),
                                     preview_id=preview_id, selected=selected))


@bp.get("/orders/<order_id>")
@require_auth
def workspace(order_id):
    with get_db() as db:
        selected_ids = [value for value in request.args.get("orders", "").split(",") if value]
        return jsonify(ShipmentService(db, is_admin=is_current_user_admin()).workspace(order_id, selected_ids or None, request.args.get("contact")))


@bp.get("/queue")
@require_auth
def shipping_queue():
    removed = request.args.get("removed") == "1"
    admin = removed and is_current_user_admin()
    if removed and not admin:
        return jsonify(error="Admin access required"), 403
    with get_db() as db:
        return jsonify(ShipmentService(db, is_admin=admin).shipping_queue(removed=removed))


@bp.post("/lists/<item_id>")
@require_admin
def change_shipping_list(item_id):
    change = parse(ShippingListChange)
    with get_db() as db:
        ShipmentService(db, is_admin=True).change_list(item_id, change, actor())
        return jsonify(success=True)


@bp.get("/history")
@require_auth
def shipment_history():
    try:
        page = int(request.args.get("page", "1"))
    except ValueError as exc:
        raise ValidationError("Use a positive page number") from exc
    removed = request.args.get("removed") == "1"
    admin = removed and is_current_user_admin()
    if removed and not admin:
        return jsonify(error="Admin access required"), 403
    with get_db() as db:
        return jsonify(ShipmentService(db, is_admin=admin).history(
            page, request.args.get("search", ""), removed=removed))


@bp.get("/orders/<order_id>/contacts")
@require_auth
def contacts(order_id):
    with get_db() as db:
        ShipmentService(db).order(order_id)
        return jsonify({"source": "fedex_csv", "contacts": saved_fedex_contacts(db, request.args.get("search", ""))})


@bp.get("/contacts")
@require_auth
def address_book():
    with get_db() as db:
        return jsonify({"source": "fedex_csv", "contacts": saved_fedex_contacts(db, request.args.get("search", ""))})


@bp.post("/contacts/import")
@require_admin
def import_contacts():
    uploaded = request.files.get("file")
    if uploaded is None:
        raise ValidationError("Select a FedEx address-book CSV export")
    content = uploaded.stream.read(MAX_CSV_BYTES + 1)
    with get_db() as db:
        return jsonify({"imported": import_fedex_contacts(db, content, actor()), "source": "fedex_csv"})


@bp.put("/orders/<order_id>/packing")
@require_auth
def save_packing(order_id):
    draft = parse(PackingDraft)
    with get_db() as db:
        service = ShipmentService(db, is_admin=is_current_user_admin())
        return jsonify(service.serialize(service.save_draft(order_id, draft, actor()), db))


@bp.post("/orders/<order_id>/packing/release")
@require_auth
def release_packing(order_id):
    payload = parse(PackingRelease)
    with get_db() as db:
        return jsonify({"order_ids": ShipmentService(db).release_draft(
            order_id, payload.shipment_id, payload.expected_revision, actor())})


@bp.post("/orders/<order_id>/reopen")
@require_admin
def reopen_shipment(order_id):
    payload = parse(ShipmentReopen)
    with get_db() as db:
        service = ShipmentService(db, is_admin=True)
        shipment = service.reopen(order_id, payload.shipment_id, payload.expected_revision, actor(),
                                  confirmed_no_shipment=payload.confirmed_no_shipment)
        return jsonify(service.serialize(shipment, db))


@bp.post("/orders/<order_id>/create")
@require_auth
def create_shipment(order_id):
    payload = parse(ShipmentCreationRequest)
    with get_db() as db:
        service = ShipmentService(db, is_admin=is_current_user_admin())
        return jsonify(service.serialize(service.create(
            order_id, payload.expected_revision, actor(), confirm_high_shipping_cost=payload.confirm_high_shipping_cost,
            service_override=payload.service_override,
            confirmed_production_shipment_id=payload.confirmed_production_shipment_id), db))


@bp.post("/orders/<order_id>/handoff")
@require_auth
def handoff(order_id):
    from app.services.print_job_service import emit_orders_update

    payload = parse(ShipmentHandoff)
    with get_db() as db:
        service = ShipmentService(db, is_admin=is_current_user_admin())
        shipment = service.handoff(order_id, payload.shipment_id, payload.expected_revision, payload.order_ids, actor())
        result = service.serialize(shipment, db)
    emit_orders_update("FedEx carrier handoff recorded")
    return jsonify(result)


@bp.post("/orders/<order_id>/inflow-sync")
@require_auth
def retry_inflow(order_id):
    payload = parse(ShipmentCreate)
    with get_db() as db:
        service = ShipmentService(db, is_admin=is_current_user_admin())
        return jsonify(service.serialize(service.retry_inflow(order_id, payload.expected_revision, actor()), db))


@bp.post("/orders/<order_id>/rates")
@require_auth
def quote_rates(order_id):
    payload = parse(ShipmentCreate)
    with get_db() as db:
        service = ShipmentService(db, is_admin=is_current_user_admin())
        return jsonify(service.serialize(service.quote_rates(order_id, payload.expected_revision, actor()), db))


@bp.get("/orders/<order_id>/labels/<int:index>")
@require_auth
def label(order_id, index):
    with get_db() as db:
        service = ShipmentService(db, is_admin=is_current_user_admin())
        service.order(order_id)
        shipment = service.get(order_id)
        if not shipment:
            raise ValidationError("Create the shipment first")
        original = request.args.get("original") == "1"
        return send_file(BytesIO(service.label(shipment.id, index, original=original)), mimetype="application/pdf",
                         download_name=f"{'carrier-original' if original else shipment.environment + '-4x6'}-{order_id}-box-{index + 1}.pdf", as_attachment=True)


@bp.post("/orders/<order_id>/labels/<int:index>/print")
@require_auth
def reprint(order_id, index):
    with get_db() as db:
        service = ShipmentService(db, is_admin=is_current_user_admin())
        service.order(order_id)
        shipment = service.get(order_id)
        if not shipment:
            raise ValidationError("Create the shipment first")
        job = service.queue_label(shipment, index, actor())
        db.commit()
        return jsonify({"job_id": job.id, "status": job.status})
