"""Admin pairing and a separate label-only API for the dev Brother printer."""
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from flask import Blueprint, jsonify, request, send_file

from app.api.auth_middleware import get_current_user_email, is_dev_auth_bypass_enabled, require_admin
from app.database import get_db
from app.services.label_printer_service import LabelPrinterService
from app.services.print_job_service import emit_orders_update
from app.utils.exceptions import ValidationError

bp = Blueprint("label_printer", __name__, url_prefix="/api/system")
DEV_HOST = "dev-techhub.pythonanywhere.com"
DEV_ORIGIN = f"https://{DEV_HOST}"
ROOT = Path(__file__).resolve().parents[4]
# The deployment directory may be a link to a release directory.
DEV_CHECKOUT = ROOT.name == "techhub-dns-dev" or ROOT == Path("/home/techhub/techhub-dns-dev").resolve()
PC_FILES = (
    "SETUP.cmd", "PRINT-TEST-LABEL.cmd", "START-LABEL-AGENT.cmd",
    "label_agent.py", "native_printer.py", "requirements.txt", "READ-ME-FIRST.txt",
)


@bp.before_request
def dev_only():
    # PythonAnywhere can forward external HTTPS over HTTP (see routes/auth.py).
    # Check the exact host independently of the internal scheme. Admin writes
    # still require the public HTTPS Origin and the PC uses a fixed HTTPS URL.
    if request.host.lower() not in {DEV_HOST, f"{DEV_HOST}:443"}:
        return jsonify(error="Open printer settings at https://dev-techhub.pythonanywhere.com/settings."), 404
    if not DEV_CHECKOUT:
        return jsonify(error="The dev web app is using an unexpected deployment folder. Check its startup command."), 404
    if is_dev_auth_bypass_enabled():
        return jsonify(error="Printer pairing requires normal TechHub sign-in. Local login bypass is enabled."), 404
    if request.method == "POST" and not request.is_json:
        return jsonify(error="Expected a JSON request"), 400


@bp.after_request
def private_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/label-printer")
@require_admin
def status():
    with get_db() as db:
        return jsonify(LabelPrinterService(db).status())


@bp.get("/label-printer/download")
@require_admin
def download():
    # Never archive a directory from the server. Only these tracked sources
    # belong on a workstation, even when a local setup has left runtime files.
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for name in PC_FILES:
            content = (ROOT / "ops" / "label_printer" / name).read_bytes()
            if name.endswith(".cmd"):
                content = content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            archive.writestr(name, content)
    output.seek(0)
    return send_file(output, mimetype="application/zip", as_attachment=True,
                     download_name="techhub-brother-dev.zip")


@bp.post("/label-printer/code", defaults={"issue_code": True})
@bp.post("/label-printer/disconnect", defaults={"issue_code": False})
@require_admin
def manage(issue_code):
    if request.headers.get("Origin") != DEV_ORIGIN:
        return jsonify(error="Open Settings directly on TechHub dev"), 403
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValidationError("Expected a printer setup request")
    with get_db() as db:
        service = LabelPrinterService(db)
        if issue_code:
            result = service.issue(get_current_user_email())
        else:
            service.disconnect(payload.get("pairing_id"), get_current_user_email())
            result = {"success": True}
        db.commit()
        return jsonify(result)


# Each machine endpoint authenticates separately from the browser. It accepts
# neither the picklist credential nor an operator's website session.
@bp.post("/print-agent/labels/pair")
def pair():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValidationError("Expected a printer setup request")
    with get_db() as db:
        LabelPrinterService(db).pair(request.headers.get("Authorization", ""), payload)
        db.commit()
        return jsonify(paired=True)


@bp.post("/print-agent/labels/claim-next")
def claim():
    with get_db() as db:
        result = LabelPrinterService(db).claim(request.headers.get("Authorization", ""))
        db.commit()
    if result.get("failed_job_id"):
        emit_orders_update("Sandbox label preparation failed")
    return jsonify(result)


@bp.post("/print-agent/labels/jobs/<uuid:job_id>/complete", defaults={"success": True})
@bp.post("/print-agent/labels/jobs/<uuid:job_id>/fail", defaults={"success": False})
def finish(job_id, success):
    with get_db() as db:
        LabelPrinterService(db).finish(
            request.headers.get("Authorization", ""), str(job_id), success=success
        )
        db.commit()
    emit_orders_update("Sandbox label print status updated")
    return jsonify(success=True)
