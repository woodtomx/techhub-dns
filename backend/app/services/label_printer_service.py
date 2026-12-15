"""One admin-paired Windows workstation for the FedEx label queue."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError

from app.models.print_job import PrintJob, PrintJobDocumentType, PrintJobStatus
from app.models.system_setting import SystemSetting
from app.services.audit_service import AuditService
from app.services.print_job_service import PrintJobService
from app.services.shipment_service import ShipmentService
from app.utils.exceptions import ConflictError, DNSApiError, ValidationError
from app.utils.timezone import to_utc_iso_z

# Internal only, outside the allowlist of editable /settings keys.
SETTING = "dev_fedex_label_printer_v1"
PAIR_SECONDS = 600
POLL_SECONDS = 15


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def _denied():
    raise DNSApiError("PAIRING_REQUIRED", "Invalid or expired printer authorization", 401)


def _device_key(header: str) -> str:
    # Separate namespace from the picklist agent's shared key.
    if not re.fullmatch(r"Bearer ql1_[0-9a-f]{64}", header):
        _denied()
    return _digest(header.removeprefix("Bearer "))


def _date(timestamp):
    if timestamp:
        return to_utc_iso_z(datetime.fromtimestamp(timestamp, timezone.utc))
    return None


class LabelPrinterService:
    def __init__(self, db, *, environment="sandbox"):
        if environment not in {"production", "sandbox"}:
            raise ValueError("Unknown FedEx environment")
        self.environment = environment
        self.setting = "prod_fedex_label_printer_v1" if environment == "production" else SETTING
        self.db = db
        self.jobs = PrintJobService(db)
        self.audit = AuditService(db)

    def _read(self, *, lock=True):
        query = self.db.query(SystemSetting).filter_by(key=self.setting)
        row = (query.with_for_update() if lock else query).first()
        return row, json.loads(row.value) if row and row.value else {}

    def _write(self, row, data, actor=None):
        if row is None:
            row = SystemSetting(key=self.setting, description="FedEx label printer pairing")
            self.db.add(row)
        row.value = json.dumps(data)
        if actor:
            row.updated_by = actor
        try:
            self.db.flush()
        except IntegrityError as exc:
            raise ConflictError("Printer setup changed. Refresh Settings.") from exc

    def status(self):
        _, data = self._read(lock=False)
        now = time.time()
        paired = bool(data.get("key_hash"))
        last_seen = data.get("last_seen")
        waiting = self.jobs.shipping_labels(self.environment).filter(PrintJob.status == PrintJobStatus.PENDING)
        return {
            "paired": paired,
            "online": paired and bool(last_seen) and now - last_seen < 4 * POLL_SECONDS,
            "last_seen": _date(last_seen),
            "pc": data.get("pc"),
            "printer": data.get("printer"),
            "pending": waiting.count(),
            "pairing_id": data.get("pairing_id"),
            "expires_at": _date(data.get("expires")) if data.get("expires", 0) > now else None,
        }

    def issue(self, actor):
        row, data = self._read()
        if data.get("key_hash"):
            raise ConflictError("Disconnect the paired printer before changing PCs.")
        raw = secrets.token_hex(10).upper()
        expires = int(time.time()) + PAIR_SECONDS
        pairing_id = str(uuid.uuid4())
        self._write(row, {
            "code_hash": _digest(raw), "expires": expires, "pairing_id": pairing_id,
        }, actor)
        self.audit.log_system_action("label_pairing_code_issued", entity_id=pairing_id, user_id=actor)
        return {
            "code": "-".join(raw[i:i+4] for i in range(0, len(raw), 4)),
            "pairing_id": pairing_id, "expires_at": _date(expires),
        }

    def disconnect(self, pairing_id, actor):
        row, data = self._read()
        if not pairing_id or data.get("pairing_id") != pairing_id:
            raise ConflictError("Printer setup changed. Refresh Settings.")
        self._write(row, {}, actor)
        self.audit.log_system_action("label_printer_disconnected", entity_id=pairing_id, user_id=actor)
        # In-flight labels keep their claim. A lost acknowledgement must never
        # put a possibly printed shipping label back in the pending queue.

    def pair(self, header, payload):
        key_hash = _device_key(header)
        code = str(payload.get("code", "")).strip().replace("-", "").upper()
        if not re.fullmatch(r"[A-F0-9]{20}", code):
            _denied()
        names = {}
        for field in ("pc", "printer"):
            value = payload.get(field)
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or not value.isprintable():
                raise ValidationError("Supply the print PC and Windows queue names")
            names[field] = value.strip()
        row, data = self._read()
        if data.get("expires", 0) <= time.time() or not hmac.compare_digest(
            data.get("code_hash", ""), _digest(code)
        ):
            _denied()
        # The row lock and replacement consume the code in the same transaction.
        self._write(row, {
            **names, "key_hash": key_hash, "pairing_id": data["pairing_id"],
        })
        self.audit.log_system_action(
            "label_printer_paired", entity_id=data["pairing_id"],
            user_id=row.updated_by, audit_metadata=names,
        )

    def _authorize(self, header):
        presented = _device_key(header)
        row, data = self._read()
        if not hmac.compare_digest(data.get("key_hash", ""), presented):
            _denied()
        return row, data

    def claim(self, header):
        row, data = self._authorize(header)
        data["last_seen"] = int(time.time())
        active = data.get("active")
        if active:
            job = self.jobs.shipping_labels(self.environment).filter(PrintJob.id == active).with_for_update().first()
            if (job and job.status == PrintJobStatus.CLAIMED and
                    job.claim_expires_at and job.claim_expires_at > datetime.utcnow()):
                self._write(row, data)
                return {"job": None, "waiting_for_confirmation": True}
            data.pop("active", None)

        job = self.jobs.claim_next_pending_job(
            claim_timeout_seconds=300,
            document_types=(PrintJobDocumentType.SHIPPING_LABEL,),
            label_environment=self.environment,
        )
        result = {"job": None}
        if job:
            # Only deliver the PDF for the job just claimed. No caller-supplied
            # file path or job ID can select a document for download.
            try:
                shipment_id, index = job.file_path.removeprefix("fedex://").split("/")
                content = ShipmentService(self.db).label(shipment_id, int(index))
            except (DNSApiError, ValueError, KeyError, TypeError):
                self.jobs.mark_failed(
                    job.id, error_message="Could not prepare the saved 4 x 6 PDF. Check Download 4 × 6 label PDF in Shipping."
                )
                result["failed_job_id"] = job.id
            else:
                data["active"] = job.id
                result["job"] = {
                    "id": job.id, "document_type": job.document_type,
                    "pdf": base64.b64encode(content).decode("ascii"),
                }
                self.audit.log_order_action(
                    job.order_id, "shipping_label_claimed", user_id=job.requested_by,
                    audit_metadata={"print_job_id": job.id, "pc": data["pc"], "printer": data["printer"]},
                )
        self._write(row, data)
        return result

    def finish(self, header, job_id, *, success):
        row, data = self._authorize(header)
        if success and data.get("completed") == job_id:
            return  # Lost HTTP response after commit. Acknowledge without reprinting.
        if data.get("active") != job_id:
            raise ConflictError("This label is not assigned to this PC.")
        job = self.jobs.shipping_labels(self.environment).filter(PrintJob.id == job_id).with_for_update().first()
        if (not job or job.status != PrintJobStatus.CLAIMED or not job.claim_expires_at
                or job.claim_expires_at <= datetime.utcnow()):
            raise ConflictError("Label claim expired. Check the Brother before reprinting.")
        if success:
            self.jobs.mark_completed(job_id)
            data["completed"] = job_id
        else:
            self.jobs.mark_failed(job_id, error_message="Windows did not confirm printing. Check the Brother before reprinting.")
        data.pop("active")
        data["last_seen"] = int(time.time())
        self._write(row, data)
