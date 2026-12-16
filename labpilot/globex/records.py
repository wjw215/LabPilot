from .money import Money
from .sku import Sku
from .product import Product, ProductHighlight


def _sku(sku_id: str, spec: str, major: float, currency: str, stock: int) -> Sku:
    return Sku(sku_id=sku_id, spec=spec, price=Money.from_major_units(major, currency), stock=stock)


def _product_from_record(record: dict) -> Product:
    """把版本化 JSONL 记录还原为领域对象。"""
    return Product(
        product_id=record["product_id"],
        title=record["title"],
        brand=record["brand"],
        category=record["category"],
        origin_country=record["origin_country"],
        description=record["description"],
        highlights=[ProductHighlight(item["label"], item.get("detail", "")) for item in record.get("highlights", [])],
        ships_to=list(record.get("ships_to", [])),
        skus=[
            _sku(item["sku_id"], item["spec"], item["price_major"], item["currency"], item["stock"])
            for item in record["skus"]
        ],
        source_platform=record.get("source_platform", ""),
        external_product_id=record.get("external_product_id", ""),
        canonical_product_id=record.get("canonical_product_id", ""),
        material_tags=list(record.get("material_tags", [])),
        weight_kg=float(record.get("weight_kg", 0.0)),
        dimensions_cm=dict(record.get("dimensions_cm", {})),
        tax_category=record.get("tax_category", ""),
        rating_summary=record.get("rating_summary"),
        updated_at=record.get("updated_at", ""),
        source_language=record.get("source_language", ""),
        source_locale=record.get("source_locale", ""),
        localized_category=record.get("localized_category", ""),
        localized_material=record.get("localized_material", ""),
        data_provenance=record.get("data_provenance", ""),
    )
