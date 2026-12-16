"""Exercise admin pairing, the dev queue and real 4 x 6 PDFs in an isolated DB."""
import base64
import io
import json
import os
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from datetime import datetime, timedelta
from unittest.mock import Mock
from zipfile import ZipFile

import pymupdf
import pytest
from flask import Flask, g, request
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from werkzeug.middleware.proxy_fix import ProxyFix

os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")

from app.api import auth_middleware
from app.api.middleware import register_error_handlers
from app.api.routes import label_printer as routes
from app.api.routes import system
from app.database import Base
from app.models import Order, PrintJob, Shipment, SystemSetting
from app.models.audit_log import SystemAuditLog
from app.services.label_printer_service import SETTING

ADMIN = "/api/system/label-printer"
DEVICE = "/api/system/print-agent/labels"
ORIGIN = routes.DEV_ORIGIN
KEY = "ql1_" + "4a" * 32
BROWSER = {"Origin": ORIGIN, "X-Test-Role": "admin"}
AGENT = {"Authorization": "Bearer " + KEY}


@pytest.fixture
def server(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'jobs.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, autoflush=False)
    monkeypatch.setattr(routes, "get_db", factory)
    monkeypatch.setattr(routes, "DEV_CHECKOUT", True)
    monkeypatch.setattr(routes, "is_dev_auth_bypass_enabled", lambda: False)
    monkeypatch.setattr(routes, "emit_orders_update", Mock())
    monkeypatch.setattr(auth_middleware, "is_current_user_admin", lambda: g.user_id == "admin")
    monkeypatch.setattr(system.settings, "picklist_print_agent_token", None)
    app = Flask(__name__)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)
    app.register_blueprint(routes.bp)
    app.register_blueprint(system.bp)
    register_error_handlers(app)

    @app.before_request
    def fake_signed_in_user():
        g.user_id = request.headers.get("X-Test-Role")
        g.user_email = "admin@example.test" if g.user_id else None

    with app.test_client() as client:
        yield client, factory
    engine.dispose()


def issue(client):
    response = client.post(ADMIN + "/code", base_url=ORIGIN, headers=BROWSER, json={})
    assert response.status_code == 200
    assert "no-store" in response.cache_control.to_header()
    return response.json


def pair(client, code, headers=AGENT):
    return client.post(DEVICE + "/pair", base_url=ORIGIN, headers=headers, json={
        "code": code, "pc": "PC-DESK", "printer": "Brother QL-1110NWB",
    })


def status(client):
    return client.get(ADMIN, base_url=ORIGIN, headers=BROWSER).json


def post(client, path="/claim-next", headers=AGENT):
    return client.post(DEVICE + path, base_url=ORIGIN, headers=headers, json={})


def seed(factory, *, environment="sandbox", label=True, bad_pdf=False):
    with pymupdf.open() as pdf:
        pdf.new_page(width=288, height=432).insert_text((24, 80), "TEST LABEL")
        content = pdf.tobytes() if not bad_pdf else b"wrong"
    with factory() as db:
        order = Order(inflow_order_id=f"TH-{environment}-{label}", status="shipping")
        db.add(order)
        db.flush()
        shipment = Shipment(order_id=order.id, environment=environment, status="created", draft={},
                            packages=[{"encoded_label": base64.b64encode(content).decode()}])
        db.add(shipment)
        db.flush()
        job = PrintJob(order_id=order.id, document_type="shipping_label" if label else "picklist",
                       trigger_source="automatic", file_path=f"fedex://{shipment.id}/0" if label else "picklist.pdf")
        db.add(job)
        db.flush()
        job_id = job.id
        db.commit()
        return job_id


@pytest.mark.parametrize("forwarded_host", ["dev-techhub.pythonanywhere.com", "dev-techhub.pythonanywhere.com:443"])
def test_pythonanywhere_proxy_supports_laptop_setup_and_separate_pc(server, forwarded_host):
    client, _ = server
    proxy = {"X-Forwarded-Proto": "http", "X-Forwarded-Host": forwarded_host}
    laptop = {**BROWSER, **proxy}
    pc = {**AGENT, **proxy}
    response = client.get(ADMIN, base_url=ORIGIN, headers=laptop)
    assert response.status_code == 200
    assert response.json["paired"] is False
    assert client.get(ADMIN + "/download", base_url=ORIGIN, headers=laptop).status_code == 200
    response = client.post(ADMIN + "/code", base_url=ORIGIN, headers=laptop, json={})
    assert response.status_code == 200
    assert pair(client, response.json["code"], headers=pc).status_code == 200
    assert post(client, headers=pc).json == {"job": None}
    assert client.get(ADMIN, base_url=ORIGIN, headers=laptop).json["online"] is True


def test_dev_proxy_still_rejects_other_hosts_untrusted_origins_and_local_bypass(server, monkeypatch):
    client, _ = server
    proxy = {"X-Forwarded-Proto": "http"}
    for host in ("techhub.pythonanywhere.com", "dev-techhub.pythonanywhere.com.example.org",
                 "dev-techhub.pythonanywhere.com:8080"):
        headers = {**BROWSER, **proxy, "X-Forwarded-Host": host}
        assert client.get(ADMIN, base_url=ORIGIN, headers=headers).status_code == 404
    for origin in ("http://dev-techhub.pythonanywhere.com", "https://techhub.pythonanywhere.com", ""):
        headers = {**BROWSER, **proxy, "Origin": origin}
        assert client.post(ADMIN + "/code", base_url=ORIGIN, headers=headers, json={}).status_code == 403
    monkeypatch.setattr(routes, "is_dev_auth_bypass_enabled", lambda: True)
    assert client.get(ADMIN, base_url=ORIGIN, headers=BROWSER).status_code == 404


def test_admin_and_dev_only(server, monkeypatch):
    client, _ = server
    for path in ("", "/download", "/code", "/disconnect"):
        method = client.post if path in ("/code", "/disconnect") else client.get
        for role, expected in ((None, 401), ("user", 403)):
            headers = {"Origin": ORIGIN, **({"X-Test-Role": role} if role else {})}
            assert method(ADMIN + path, base_url=ORIGIN, headers=headers, json={}).status_code == expected
    assert client.post(ADMIN + "/code", base_url=ORIGIN, headers={**BROWSER, "Origin": "https://elsewhere.test"}, json={}).status_code == 403
    assert client.get(ADMIN, base_url="https://techhub.pythonanywhere.com", headers=BROWSER).status_code == 404
    assert post(client, headers=BROWSER).status_code == 401
    monkeypatch.setattr(routes, "DEV_CHECKOUT", False)
    assert post(client).status_code == 404
    assert client.get(ADMIN, base_url=ORIGIN, headers=BROWSER).status_code == 404


def test_admin_download_only_includes_the_clean_windows_files(server):
    client, _ = server
    result = client.get(ADMIN + "/download", base_url=ORIGIN, headers=BROWSER)
    assert result.status_code == 200
    with ZipFile(io.BytesIO(result.data)) as archive:
        assert set(archive.namelist()) == set(routes.PC_FILES)
        assert b"label_agent.py alignment" in archive.read("CHECK-ALIGNMENT.cmd")
        assert b"CHECK-ALIGNMENT.cmd" in archive.read("READ-ME-FIRST.txt")
        assert not any(n.endswith((".env", ".dpapi", ".json", ".pdf")) for n in archive.namelist())
        assert b"\r\n" in archive.read("SETUP.cmd")
        assert b"AGENT_TOKEN" not in archive.read("label_agent.py")


def test_expired_rotated_and_replayed_codes_and_secret_redaction(server, monkeypatch):
    client, factory = server
    expired = issue(client)
    with monkeypatch.context() as m:
        m.setattr("app.services.label_printer_service.time.time", lambda: 4102444800)
        assert pair(client, expired["code"]).status_code == 401
    current = issue(client)
    assert pair(client, expired["code"]).status_code == 401
    assert pair(client, current["code"], headers=BROWSER).status_code == 401
    assert pair(client, current["code"].lower().replace("-", "")).status_code == 200
    assert pair(client, current["code"]).status_code == 401
    assert client.post(ADMIN + "/code", base_url=ORIGIN, headers=BROWSER, json={}).status_code == 409
    with factory() as db:
        settings = db.query(SystemSetting).filter_by(key=SETTING).one().value
        audit = json.dumps([e.audit_metadata for e in db.query(SystemAuditLog)])
    assert "code_hash" not in settings
    for raw in (KEY, current["code"], current["code"].replace("-", "")):
        assert raw not in settings + audit + json.dumps(status(client))
    assert "key_hash" not in status(client)


def test_claim_only_sandbox_ack_once_and_disconnect(server, monkeypatch):
    client, factory = server
    picklist = seed(factory, label=False)
    production = seed(factory, environment="production")
    label = seed(factory)
    setup = issue(client)
    assert pair(client, setup["code"]).status_code == 200
    assert status(client)["pending"] == 1
    assert post(client, headers={"Authorization": "Bearer ql1_" + "0"*64}).status_code == 401
    response = post(client)
    assert response.status_code == 200
    job = response.json["job"]
    assert job["id"] == label and job["document_type"] == "shipping_label"
    with pymupdf.open(stream=base64.b64decode(job["pdf"]), filetype="pdf") as pdf:
        assert list(pdf[0].rect) == [0, 0, 288, 432]
        assert "TEST LABEL" in pdf[0].get_text()
    assert post(client).json["job"] is None
    assert post(client, f"/jobs/{picklist}/complete").status_code == 409
    assert post(client, f"/jobs/{production}/fail").status_code == 409
    assert post(client, f"/jobs/{label}/complete").status_code == 200
    assert post(client, f"/jobs/{label}/complete").status_code == 200
    assert post(client).json["job"] is None
    info = status(client)
    assert info["pc"] == "PC-DESK" and info["online"] and info["pending"] == 0
    with factory() as db:
        assert db.get(PrintJob, label).status == "completed"
        assert db.get(PrintJob, picklist).status == db.get(PrintJob, production).status == "pending"
        assert db.query(SystemAuditLog).filter_by(action="shipping_label_printed").count() == 1
    monkeypatch.setattr(system.settings, "picklist_print_agent_token", "fake-existing-agent")
    assert client.post("/api/system/print-agent/claim-next", base_url=ORIGIN, headers=AGENT, json={}).status_code == 401
    assert client.post(ADMIN + "/disconnect", base_url=ORIGIN, headers=BROWSER, json={"pairing_id": "stale"}).status_code == 409
    assert client.post(ADMIN + "/disconnect", base_url=ORIGIN, headers=BROWSER, json={"pairing_id": setup["pairing_id"]}).status_code == 200
    assert post(client).status_code == 401
    assert not status(client)["paired"]


@pytest.mark.parametrize("failure", ["bad_pdf", "timeout", "windows"])
def test_failures_never_resubmit_a_label(server, failure):
    client, factory = server
    label = seed(factory, bad_pdf=failure == "bad_pdf")
    assert pair(client, issue(client)["code"]).status_code == 200
    result = post(client).json
    if failure == "bad_pdf":
        assert result["failed_job_id"] == label and result["job"] is None
    elif failure == "timeout":
        with factory() as db:
            db.get(PrintJob, label).claim_expires_at = datetime.utcnow() - timedelta(minutes=1)
            db.commit()
        assert post(client, f"/jobs/{label}/complete").status_code == 409
    else:
        assert post(client, f"/jobs/{label}/fail").status_code == 200
    assert post(client).json["job"] is None
    with factory() as db:
        assert db.get(PrintJob, label).status == "failed"


def test_pc_pairing_to_spooler_and_lost_completion_reply(server, tmp_path, monkeypatch):
    """Run the PC's actual HTTP payloads through Flask. No network, real keys or printers."""
    client, factory = server
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "ops" / "label_printer"))
    import label_agent as agent

    monkeypatch.setattr(agent, "RECEIPT", tmp_path / "receipt.json")
    monkeypatch.setattr(agent, "device_key", lambda **_: KEY)
    monkeypatch.setattr(agent.socket, "gethostname", lambda: "PRINT-PC")
    monkeypatch.setattr(agent.getpass, "getpass", lambda _: issue(client)["code"])
    label = seed(factory)
    assert agent.BASE == ORIGIN + DEVICE

    class LocalSession:
        headers = {}
        dropped = False

        def post(self, url, **kwargs):
            assert url.startswith(agent.BASE + "/") and kwargs["allow_redirects"] is False
            res = client.post(url.removeprefix(ORIGIN), base_url=ORIGIN, headers=self.headers, json=kwargs["json"])
            if url.endswith("/complete") and not self.dropped:
                self.dropped = True
                assert res.status_code == 200
                raise agent.requests.Timeout()
            return Mock(status_code=res.status_code, json=res.get_json, headers=res.headers)

    session = LocalSession()
    printer = "Brother QL-1110NWB"
    agent.pair(session, printer)
    job = agent.post(session, "claim-next")["job"]
    assert status(client)["pc"] == "PRINT-PC"
    dc = Mock()
    dc.GetDeviceCaps.side_effect = {"x": 9, "y": 10, "width": 1200, "height": 1850}.get
    caps = Mock(PHYSICALOFFSETX="x", PHYSICALOFFSETY="y", HORZRES="width", VERTRES="height")

    @contextmanager
    def windows_printer(name):
        assert name == printer
        yield dc, caps, (300, 300), (1220, 1880)

    monkeypatch.setattr(agent.native_printer, "printer_dc", windows_printer)
    with patch("PIL.ImageWin.Dib") as dib:
        with pytest.raises(agent.requests.Timeout):
            agent.process(session, printer, job)
        assert agent.RECEIPT.exists()
        agent.resume(session)
        assert not agent.RECEIPT.exists()
        dc.StartDoc.assert_called_once()
        dc.EndDoc.assert_called_once()
        dib.return_value.draw.assert_called_once()
    assert agent.post(session, "claim-next")["job"] is None
    with factory() as db:
        assert db.get(PrintJob, label).status == "completed"
        assert db.query(SystemAuditLog).filter_by(action="shipping_label_printed").count() == 1


def test_production_pairing_download_and_queue_are_separate(server, monkeypatch):
    from app.services import shipping_environment as deployment
    client, factory = server
    test_job = seed(factory)
    prod_job = seed(factory, environment="production")
    assert pair(client, issue(client)["code"]).status_code == 200
    monkeypatch.setattr(deployment, "ROOT", deployment.PRODUCTION_ROOT.resolve())
    assert client.get(ADMIN, base_url="https://" + deployment.LIVE_HOST, headers=BROWSER).status_code == 403
    monkeypatch.setattr(deployment.settings, "fedex_environment", "production")
    origin = "https://" + deployment.LIVE_HOST
    browser = {**BROWSER, "Origin": origin}
    pc = {"Authorization": "Bearer ql1_" + "9d" * 32}
    assert client.get(ADMIN, base_url=ORIGIN, headers=BROWSER).status_code == 404
    assert client.post(ADMIN + "/code", base_url=origin, headers=BROWSER, json={}).status_code == 403
    assert client.post(DEVICE + "/claim-next", base_url=origin, headers=AGENT, json={}).status_code == 401
    response = client.get(ADMIN + "/download", base_url=origin, headers=browser)
    assert "production.zip" in response.headers["Content-Disposition"]
    with ZipFile(io.BytesIO(response.data)) as archive:
        assert set(archive.namelist()) == set(routes.PC_FILES)
        assert b"label_agent.py alignment" in archive.read("CHECK-ALIGNMENT.cmd")
        assert b"CHECK-ALIGNMENT.cmd" in archive.read("READ-ME-FIRST.txt")
        source = archive.read("label_agent.py")
        compile(source, "label_agent.py", "exec")
        assert b"PRODUCTION = True" in source
        assert origin.encode() in archive.read("READ-ME-FIRST.txt")
    code = client.post(ADMIN + "/code", base_url=origin, headers=browser, json={}).json["code"]
    assert client.post(DEVICE + "/pair", base_url=origin, headers=pc, json={
        "code": code, "pc": "DESK", "printer": "Brother QL-1110NWB"}).status_code == 200
    assert client.get(ADMIN, base_url=origin, headers=browser).json["pending"] == 1
    assert client.post(DEVICE + "/claim-next", base_url=origin, headers=pc, json={}).json["job"]["id"] == prod_job
    assert client.post(f"{DEVICE}/jobs/{test_job}/complete", base_url=origin, headers=pc, json={}).status_code == 409
    assert client.post(f"{DEVICE}/jobs/{prod_job}/complete", base_url=origin, headers=pc, json={}).status_code == 200
    monkeypatch.setattr(deployment, "ROOT", deployment.DEV_ROOT.resolve())
    monkeypatch.setattr(deployment.settings, "fedex_environment", "sandbox")
    assert post(client).json["job"]["id"] == test_job
