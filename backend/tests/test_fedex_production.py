"""Simulated production checkout. Never contact FedEx, inFlow or a real printer."""
import json
from unittest.mock import patch

import httpx
import pytest
from flask import Flask

from app.api.routes import shipments
from app.config import settings
from app.services import shipping_environment as deployment
from app.services.fedex_service import FedExRejected, FedExService
from app.utils.exceptions import ConflictError, ValidationError
from test_shipments import RECIPIENT, carrier_reply, db, plan, rate_reply, service


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(deployment, "ROOT", deployment.PRODUCTION_ROOT.resolve())
    for name, value in {
        "fedex_environment": "production", "fedex_enabled": False,
        "fedex_client_id": "example-live-key", "fedex_client_secret": "example-live-secret",
        "fedex_account_number": "example-live-account", "fedex_shipper_json": json.dumps(RECIPIENT),
    }.items():
        monkeypatch.setattr(settings, name, value)


def test_same_keys_and_sandbox_default(live, monkeypatch):
    from app.config import Settings
    monkeypatch.delenv("FEDEX_ENVIRONMENT", raising=False)
    assert Settings(_env_file=None, database_url="sqlite://").fedex_environment == "sandbox"
    for mode, root, host in [("production", deployment.PRODUCTION_ROOT, "apis.fedex.com"),
                             ("sandbox", deployment.DEV_ROOT, "apis-sandbox.fedex.com")]:
        monkeypatch.setattr(deployment, "ROOT", root.resolve())
        monkeypatch.setattr(settings, "fedex_environment", mode)
        monkeypatch.setattr(settings, "fedex_enabled", True)
        monkeypatch.setattr(settings, "fedex_client_id", mode + "-key")
        service = FedExService()
        info = service.setup_status()
        assert info["configured"] and service.client_id == mode + "-key"
        assert service.base_url == "https://" + host
        assert "-key" not in json.dumps(info) and "example-live" not in json.dumps(info)
        assert [x["setting"] for x in info["checks"]] == [
            "FEDEX_ENABLED", "FEDEX_CLIENT_ID", "FEDEX_CLIENT_SECRET", "FEDEX_ACCOUNT_NUMBER", "FEDEX_SHIPPER_JSON"]
    monkeypatch.setattr(settings, "fedex_client_id", None)
    assert not FedExService().config_status()["configured"]


@pytest.mark.parametrize("site,mode", [("dev", "production"), ("live", "sandbox"), ("live", "prod"), ("dev", "")])
def test_wrong_mode_fails_before_network_or_handoff(live, monkeypatch, site, mode):
    from app.api.routes.system import _get_fedex_status
    root = deployment.DEV_ROOT if site == "dev" else deployment.PRODUCTION_ROOT
    host = deployment.DEV_HOST if site == "dev" else deployment.LIVE_HOST
    monkeypatch.setattr(deployment, "ROOT", root.resolve())
    monkeypatch.setattr(settings, "fedex_enabled", True)
    monkeypatch.setattr(settings, "fedex_environment", mode)
    with patch("app.services.fedex_service.httpx.Client", side_effect=AssertionError("unexpected FedEx request")):
        carrier = FedExService()
        assert not carrier.config_status()["configured"]
        assert "FEDEX_ENVIRONMENT" in _get_fedex_status()["details"]
        with pytest.raises(ValidationError):
            carrier.rates({}, [])
        with pytest.raises(FedExRejected):
            carrier.create_shipment({}, "test")
        with Flask(__name__).test_request_context("/", base_url="https://" + host):
            assert shipments.check_shipping_deployment()[1] == 403


def test_live_quote_without_purchase_then_explicit_activation(live, monkeypatch):
    paths = []
    def respond(request):
        assert request.url.host == "apis.fedex.com" and request.url.scheme == "https"
        paths.append(request.url.path)
        if request.url.path == "/oauth/token":
            assert b"example-live-key" in request.content and b"example-live-secret" in request.content
            return httpx.Response(200, json={"access_token": "example-access"})
        assert json.loads(request.content)["accountNumber"]["value"] == "example-live-account"
        if request.url.path == "/rate/v1/rates/quotes":
            return httpx.Response(200, json=rate_reply())
        assert request.url.path == "/ship/v1/shipments"
        return httpx.Response(200, json=carrier_reply(1))

    draft = plan().model_dump()
    boxes = [{"shipping_weight_lb": 3, "name": "Box 1"}]
    client = httpx.Client
    with patch("app.services.fedex_service.httpx.Client", side_effect=lambda **kw: client(transport=httpx.MockTransport(respond), **kw)):
        carrier = FedExService()
        assert carrier.rates(draft, boxes)[0]["amount"] == "12.34"
        with pytest.raises(ValidationError):
            carrier.build_request(draft, boxes, "order")
        with pytest.raises(FedExRejected):
            carrier.create_shipment({"accountNumber": {"value": "example-live-account"}}, "id")
        assert paths == ["/oauth/token", "/rate/v1/rates/quotes"]
        monkeypatch.setattr(settings, "fedex_enabled", True)
        carrier = FedExService()
        payload = carrier.build_request(draft, boxes, "order")
        with pytest.raises(FedExRejected):
            carrier.create_shipment({"accountNumber": {"value": "sandbox-account"}}, "id")
        assert carrier.create_shipment(payload, "id")["output"]
        assert paths.count("/ship/v1/shipments") == 1


def test_matching_confirmation_and_price_required_before_live_post(db):
    svc = service(db)
    svc.carrier.environment = "production"
    saved = svc.save_draft("order-1", plan(), "staff")
    svc.quote_rates("order-1", saved.revision, "staff")
    for value in (None, "different-shipment"):
        with pytest.raises(ValidationError, match="Confirm"):
            svc.create("order-1", saved.revision, "staff", confirmed_production_shipment_id=value)
    saved.draft = {**saved.draft, "rate_quote": {**saved.draft["rate_quote"], "environment": "sandbox"}}
    db.commit()
    with pytest.raises(ConflictError):
        svc.create("order-1", saved.revision, "staff", confirmed_production_shipment_id=saved.id)
    svc.carrier.create_shipment.assert_not_called()


def test_production_host_and_origin(live, monkeypatch):
    monkeypatch.setattr(shipments, "is_dev_auth_bypass_enabled", lambda: False)
    app = Flask(__name__)
    origin = "https://" + deployment.LIVE_HOST
    dev = "https://" + deployment.DEV_HOST
    for base, source in [(origin, dev), (dev, origin), (origin, "")]:
        with app.test_request_context("/", base_url=base, method="POST", headers={"Origin": source}):
            assert shipments.check_shipping_deployment()[1] == 403
    with app.test_request_context("/", base_url=origin, method="POST", headers={"Origin": origin}):
        assert shipments.check_shipping_deployment() is None


def test_same_env_file_format_for_both_sites(tmp_path, monkeypatch):
    from app.config import Settings
    from app.services import fedex_service
    for name in ("ENVIRONMENT", "CLIENT_ID", "CLIENT_SECRET", "ACCOUNT_NUMBER", "ENABLED", "SHIPPER_JSON"):
        monkeypatch.delenv("FEDEX_" + name, raising=False)
    for site, root, mode in [("sandbox", deployment.DEV_ROOT, ""),
                             ("production", deployment.PRODUCTION_ROOT, "FEDEX_ENVIRONMENT=production\n")]:
        env = tmp_path / ".env"
        env.write_text(mode + f"FEDEX_CLIENT_ID={site}-id\nFEDEX_CLIENT_SECRET={site}-secret\n"
                       f"FEDEX_ACCOUNT_NUMBER={site}-account\nFEDEX_ENABLED=true\n"
                       f"FEDEX_SHIPPER_JSON={json.dumps(RECIPIENT)}\n")
        config = Settings(_env_file=env, database_url="sqlite://")
        monkeypatch.setattr(deployment, "settings", config)
        monkeypatch.setattr(fedex_service, "settings", config)
        monkeypatch.setattr(deployment, "ROOT", root.resolve())
        carrier = FedExService()
        assert carrier.environment == site and carrier.config_status()["purchases_enabled"]
        assert carrier.client_id == site + "-id"
        assert carrier.client_secret == site + "-secret"
        assert carrier.account_number == site + "-account"
