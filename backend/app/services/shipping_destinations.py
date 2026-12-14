"""Match city/sub-location from order addresses to saved FedEx contacts conservatively."""
import json
import re


def normalized(value):
    return " ".join(re.findall(r"[a-z0-9]+", str(value or "").casefold()))


def order_city(order):
    return " ".join(str(((order.inflow_data or {}).get("shippingAddress") or {}).get("city") or "").split())


def packing_location_key(order):
    """Compare original delivery sites independently of the chosen FedEx contact."""
    def clean(value):
        return " ".join(str(value or "").casefold().split())

    address = (order.inflow_data or {}).get("shippingAddress") or {}
    if not isinstance(address, dict):
        return None
    city = clean(address.get("city"))
    location = clean(order.delivery_location) or city
    if not location:
        return None
    # Some satellite sites use a city as their location and a site number
    # on the company, street or suite line. Keep requester names out of it.
    site_numbers = re.findall(r"\b\d{3,}\b", clean(address.get("companyName")))
    state = clean(address.get("stateProvince") or address.get("state"))
    if state == "texas":
        state = "tx"
    postal = clean(address.get("postalCode")).split("-")[0]
    return json.dumps([location, city or location, state, postal, clean(address.get("address1")),
                       clean(address.get("address2")), site_numbers])


def mixed_locations(orders):
    if len(orders) < 2:
        return False
    keys = {packing_location_key(order) for order in orders}
    return None in keys or len(keys) > 1


def postal_matches(left, right):
    left = re.sub(r"[\s-]", "", str(left or ""))
    right = re.sub(r"[\s-]", "", str(right or ""))
    if not left or not right:
        return True
    if re.fullmatch(r"\d{5}(?:\d{4})?", left) and re.fullmatch(r"\d{5}(?:\d{4})?", right):
        return left[:5] == right[:5] and (len(left) == 5 or len(right) == 5 or left == right)
    return normalized(left) == normalized(right)


def destination_contact(order, contacts):
    address = (order.inflow_data or {}).get("shippingAddress") or {}
    city = normalized(order_city(order))
    if not city:
        return None
    candidates = [c for c in contacts if normalized(c.recipient.get("city")) == city]
    street = normalized(address.get("address1"))
    unit = normalized(address.get("address2"))
    state = normalized(address.get("stateProvince") or address.get("state"))
    postal = address.get("postalCode")
    def compatible(contact):
        r = contact.recipient
        return (not state or not normalized(r.get("state")) or state == normalized(r.get("state"))) and postal_matches(postal, r.get("postal_code")) and (not street or not normalized(r.get("address1")) or street == normalized(r.get("address1")))
    candidates = [c for c in candidates if compatible(c)]
    if unit:
        exact = [c for c in candidates if normalized(c.recipient.get("address2")) == unit]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            return None
        tokens = set(unit.split()) - {"suite", "ste", "room", "rm", "floor", "unit", "building", "bldg"}
        named = [c for c in candidates if tokens and tokens.issubset(set(normalized(c.label).split()))]
        return named[0] if len(named) == 1 else None
    # A location identifier can also be embedded in the delivery/street line.
    identifiers = set(re.findall(r"\b\d{3,}\b", normalized(" ".join(str(address.get(field) or "") for field in ("address1", "companyName")) + " " + str(order.delivery_location or ""))))
    named = [c for c in candidates if identifiers.intersection(normalized(c.label).split())]
    if len(named) == 1:
        return named[0]
    if len(candidates) == 1 and not normalized(candidates[0].recipient.get("address2")):
        return candidates[0]
    return None
