"""Original delivery locations govern combined shipments, independent of FedEx contacts."""
import pytest

from app.models.audit_log import SystemAuditLog
from app.utils.exceptions import ValidationError
from test_shipments import combined_plan, db, destination_orders, plan, service


def set_site(order, location, **address):
    order.delivery_location = location
    order.inflow_data = {**order.inflow_data, "shippingAddress": address}


def test_galveston_matches_regardless_of_case_spacing_and_requester(db):
    a, b = destination_orders(db)
    set_site(a, " galveston ", city="Galveston", stateProvince="Texas")
    set_site(b, "Galveston", city="GALVESTON", stateProvince="tx")
    a.recipient_name, b.recipient_name = "First", "Second"
    db.commit()
    svc = service(db)
    assert len({row["packing_location"] for row in svc.shipping_queue()["orders"]}) == 1
    assert not svc.workspace(a.id, [a.id, b.id])["location_conflict"]
    saved = svc.save_draft(a.id, combined_plan(db), "staff")
    assert not saved.draft["location_override"]


@pytest.mark.parametrize("field", ["location", "address1", "address2", "companyName"])
def test_dallas_sites_stay_separate_even_when_the_city_matches(db, field):
    a, b = destination_orders(db)
    for order, site in [(a, "Dallas 3300"), (b, "Dallas 3302")]:
        set_site(order, **{"location": "Dallas", "city": "Dallas", field: site})
    db.commit()
    svc = service(db)
    assert len({row["packing_location"] for row in svc.shipping_queue()["orders"]}) == 2
    with pytest.raises(ValidationError, match="Different or missing"):
        svc.save_draft(a.id, combined_plan(db), "staff")


def test_no_location_allows_singles_only(db):
    a, b = destination_orders(db)
    set_site(a, " ")
    set_site(b, None)
    db.commit()
    svc = service(db)
    with pytest.raises(ValidationError, match="Different or missing"):
        svc.save_draft(a.id, combined_plan(db), "staff")
    single = plan()
    single.recipient = combined_plan(db).recipient
    assert svc.save_draft(a.id, single, "staff").status == "draft"


def test_changed_zip_blocks_rates_before_calling_fedex(db):
    a, b = destination_orders(db)
    svc = service(db)
    saved = svc.save_draft(a.id, combined_plan(db), "staff")
    set_site(b, None, **{**b.inflow_data["shippingAddress"], "postalCode": "75001"})
    db.commit()
    with pytest.raises(ValidationError, match="Different or missing"):
        svc.quote_rates(a.id, saved.revision, "staff")
    svc.carrier.rates.assert_not_called()


def test_admin_exception_is_audited_and_rechecked_before_prices_and_labels(db):
    a, b = destination_orders(db, "3300")
    admin, staff = service(db, is_admin=True), service(db)
    draft = combined_plan(db)
    draft.location_override = True
    saved = admin.save_draft(a.id, draft, "supervisor")
    audit = db.query(SystemAuditLog).filter_by(action="shipping_packing_saved").one()
    assert audit.user_id == "supervisor"
    assert audit.audit_metadata["location_override"] and not audit.audit_metadata["manual_address_override"]
    with pytest.raises(ValidationError, match="Only an admin"):
        staff.quote_rates(b.id, saved.revision, "staff")
    staff.carrier.rates.assert_not_called()
    admin.quote_rates(a.id, saved.revision, "supervisor")
    with pytest.raises(ValidationError, match="Only an admin"):
        staff.create(b.id, saved.revision, "staff")
    staff.carrier.create_shipment.assert_not_called()
    set_site(b, "Houston", city="Houston")
    db.commit()
    with pytest.raises(ValidationError, match="locations changed"):
        admin.create(a.id, saved.revision, "supervisor")
    admin.carrier.create_shipment.assert_not_called()
    draft.expected_revision = saved.revision
    saved = admin.save_draft(a.id, draft, "supervisor")
    admin.quote_rates(a.id, saved.revision, "supervisor")
    assert admin.create(a.id, saved.revision, "supervisor").status == "created"
