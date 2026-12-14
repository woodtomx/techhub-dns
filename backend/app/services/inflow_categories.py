"""inFlow product categories shared by catalog consumers."""

INTERNAL_CATEGORY_ID = "6635bec6-4912-4dc6-8759-d7ef4d90f389"
TESTING_CATEGORY_ID = "6b6f97f8-4053-4ee3-93c7-65705632b0f2"
SHIPPING_EXCLUDED_CATEGORIES = {INTERNAL_CATEGORY_ID, TESTING_CATEGORY_ID}


def excluded_from_shipping_catalog(record: dict) -> bool:
    """Prefer the inFlow ID. Use the exact category name only when no ID was supplied."""
    category = record.get("category")
    nested = category if isinstance(category, dict) else {}
    for value in (record.get("categoryId"), nested.get("categoryId"), nested.get("id")):
        category_id = str(value or "").strip().casefold()
        if category_id:
            return category_id in SHIPPING_EXCLUDED_CATEGORIES
    name = record.get("categoryName") or nested.get("name") or nested.get("categoryName") or category
    return isinstance(name, str) and name.strip().casefold() in {"internal", "testing"}
