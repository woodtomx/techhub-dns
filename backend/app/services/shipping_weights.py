"""Preview and fill missing inFlow unit weights from a product CSV."""
import csv
import hashlib
import io
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from decimal import Decimal, ROUND_UP

from sqlalchemy.exc import IntegrityError

from app.models.shipment import ShippingProduct
from app.services.audit_service import AuditService
from app.services.shipment_service import ShipmentService
from app.utils.exceptions import ConflictError, ValidationError

MAX_WEIGHT_BYTES = 8 * 1024 * 1024
STALE = "The file or catalog changed. Preview the weights again before saving."


def _key(sku):
    # Keep punctuation and leading zeros. The storefront ID is unrelated to the inFlow ID.
    return (sku or "").strip().casefold()


def parse_weights(content):
    if len(content) > MAX_WEIGHT_BYTES:
        raise ValidationError("Choose a product CSV smaller than 8 MB.")
    try:
        reader = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        headers = [col.strip().casefold() for col in next(reader, [])]
        if len(headers) != len(set(headers)):
            raise ValidationError("The CSV has duplicate column names.")
        columns = set(headers) & {"weight", "weight (lb)", "weight_lb"}
        if "sku" not in headers or len(columns) != 1:
            raise ValidationError("Use the product export with SKU and Weight columns in pounds.")
        weight_column = columns.pop()
        rows = []
        images = 0
        parent = None
        for number, values in enumerate(reader, 2):
            if number > 50001:
                raise ValidationError("Use at most 50,000 CSV records.")
            if not any(v.strip() for v in values):
                continue
            if len(values) != len(headers):
                raise ValidationError(f"CSV record {number} has an unexpected number of columns.")
            record = dict(zip(headers, values))
            kind = record.get("item", "product").strip().lower()
            if kind == "image":
                images += 1
                continue
            if len(rows) >= 5000:
                raise ValidationError("Import up to 5,000 products and variants at a time.")
            sku = record["sku"].strip()
            name = record.get("name", "").strip()
            value = record[weight_column].strip()
            # BigCommerce groups variants beneath their Product. IDs and SKU
            # prefixes are not reliable family links. Image rows are transparent.
            if kind == "product":
                parent = record
            elif kind != "variant":
                parent = None
            inherited = kind == "variant" and parent is not None
            if inherited:
                value = parent[weight_column].strip()
                name = name or parent.get("name", "").strip()
            reason = ""
            weight = None
            if kind not in {"product", "variant"}:
                reason = "Unsupported row type"
            elif kind == "variant" and not inherited:
                reason = "Variant has no parent product"
            elif any(source.get("type", "").strip().lower() not in {"", "physical"}
                     for source in (record, parent or {})):
                reason = "Nonphysical product"
            elif not sku or len(sku) > 255:
                reason = "Missing or invalid SKU"
            elif not re.fullmatch(r"(?:[0-9]{1,6}(?:\.[0-9]{1,9})?|\.[0-9]{1,9})", value) or not 0 < Decimal(value) <= 150:
                reason = "Parent needs a valid weight" if inherited else "Needs a weight above 0 and at most 150 lb"
            elif any(re.search(r"\b(test|template)\b", source.get("name", ""), re.I)
                     for source in (record, parent or {})):
                reason = "Test or template product"
            else:
                weight = float(Decimal(value).quantize(Decimal("0.001"), rounding=ROUND_UP))
            rows.append({"row": number, "sku": sku[:255], "name": name[:500],
                         "parent_sku": parent["sku"].strip()[:255] if inherited else None,
                         "weight_lb": weight, "reason": reason})
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValidationError("Save the export as a UTF-8 CSV with quoted fields and try again.") from exc
    if not rows:
        raise ValidationError("The CSV contains no products.")
    counts = Counter(_key(r["sku"]) for r in rows)
    for row in rows:
        if not row["reason"] and counts[_key(row["sku"])] > 1:
            row["reason"] = "Duplicate SKU in CSV"
    return rows, images


def weight_import(db, content, actor, *, preview_id=None, selected=None):
    rows, images = parse_weights(content)
    applying = preview_id is not None
    catalog = ShipmentService(db).catalog(lock=applying)
    if not catalog:
        if applying:
            raise ConflictError(STALE)
        raise ValidationError("Refresh the active inFlow catalog before importing weights.")
    by_sku = defaultdict(list)
    for product in catalog:
        if product["sku"]:
            by_sku[_key(product["sku"])].append(product)
    # The store export spans many years. Count unrelated rows without listing them.
    total = len(rows)
    rows = [row for row in rows if _key(row["sku"]) in by_sku]
    ignored = total - len(rows)
    ready = {}
    for row in rows:
        row.update(status="review", inflow_name=None, saved_lb=None)
        matches = by_sku[_key(row["sku"])]
        if len(matches) > 1:
            row["reason"] = "Multiple active inFlow products"
            continue
        row["inflow_name"] = matches[0]["name"]
        if matches[0]["weight_lb"] is not None:
            saved = matches[0]["weight_lb"]
            different = row["weight_lb"] is not None and row["weight_lb"] != saved
            row.update(status="kept", inflow_name=matches[0]["name"], saved_lb=saved,
                       reason="Different saved weight kept" if different else "Already saved")
            continue
        if row["reason"]:
            continue
        product = matches[0]
        row.update(status="ready", inflow_name=product["name"], reason="Unique SKU match")
        ready[row["row"]] = product

    # Recompute the preview on every apply. Never trust a browser-supplied product ID or weight.
    fingerprint = hashlib.sha256(content)
    fingerprint.update(json.dumps([rows, {n: p["product_id"] for n, p in ready.items()}],
                                  sort_keys=True, ensure_ascii=False).encode())
    digest = fingerprint.hexdigest()
    if not applying:
        return {"preview_id": digest, "images": images, "ignored": ignored, "rows": rows}
    if digest != preview_id:
        raise ConflictError(STALE)
    if (not isinstance(selected, list) or not selected or len(selected) > len(ready)
            or any(type(n) is not int or n not in ready for n in selected)
            or len(set(selected)) != len(selected)):
        raise ValidationError("Select only ready rows from this preview.")
    chosen = set(selected)
    targets = {ready[n]["product_id"] for n in chosen}
    # The active catalog was locked during revalidation, including potential duplicate SKUs.
    existing = {p.product_id: p for p in db.query(ShippingProduct).filter(
        ShippingProduct.product_id.in_(targets), ShippingProduct.inflow_active.is_(True)).all()}
    audit = AuditService(db)
    now = datetime.utcnow()
    for row in rows:
        if row["row"] not in chosen:
            continue
        source = ready[row["row"]]
        product_id = source["product_id"]
        product = existing.get(product_id)
        if product is None or product.weight_lb is not None or _key(product.sku) != _key(row["sku"]):
            raise ConflictError(STALE)
        product.weight_lb = Decimal(str(row["weight_lb"]))
        product.updated_at, product.updated_by = now, actor
        audit.log_action("shipping_product", product_id, "weight_updated", actor,
                         new_value={"weight_lb": row["weight_lb"]},
                         audit_metadata={"source": "csv", "sku": source["sku"], "parent_sku": row["parent_sku"]})
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError(STALE) from exc
    return {"imported": len(chosen)}
