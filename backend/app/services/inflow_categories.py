"""inFlow product categories shared by catalog consumers."""

INTERNAL_CATEGORY_ID = "6635bec6-4912-4dc6-8759-d7ef4d90f389"


def is_internal_product(record: dict) -> bool:
    """Prefer the inFlow ID. Use the exact category name only when no ID was supplied."""
    category = record.get("category")
    nested = category if isinstance(category, dict) else {}
    for value in (record.get("categoryId"), nested.get("categoryId"), nested.get("id")):
        category_id = str(value or "").strip().casefold()
        if category_id:
            return category_id == INTERNAL_CATEGORY_ID
    name = record.get("categoryName") or nested.get("name") or nested.get("categoryName") or category
    return isinstance(name, str) and name.strip().casefold() == "internal"
