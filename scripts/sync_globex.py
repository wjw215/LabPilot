"""在 LabPilot 中同步 Globex 的商品检索源码，无需导入其服务和密钥配置。"""
import argparse
import ast
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "labpilot/globex"
MODULES = (
    "application/usecases/catalog_search", "application/usecases/product_media",
    "domain/catalog/product", "domain/catalog/product_search_spec",
    "domain/catalog/money", "domain/catalog/exchange_rate", "domain/catalog/sku",
    "domain/catalog/ports/product_repository", "domain/catalog/ports/retrieval_ports",
    "domain/shipping/tariff_schedule", "infrastructure/retrieval/bm25",
    "infrastructure/vector/qdrant_product_index", "infrastructure/vector/index_bootstrap",
)


def sources(app):
    def read(module):
        return (app / (module + ".py")).read_text(encoding="utf8")

    def localize(text):
        text = text.replace("from app.infrastructure.settings import Settings",
                            "from types import SimpleNamespace as Settings")
        return re.sub(r"from app\.[\w.]+\.(\w+) import ", r"from .\1 import ", text)

    for module in MODULES:
        yield Path(module).name, localize(read(module))
    # 仅摘取所需声明，排除 AgentScope、订单库和备用种子数据。
    for module, name, selected, header in [
        ("application/tools/product_search_tool", "category",
         ["_KNOWN_CATEGORIES", "_CATEGORY_ALIASES", "_normalize_category"],
         "from typing import Optional"),
        ("infrastructure/persistence/seed_products", "records", ["_sku", "_product_from_record"],
         "from .money import Money\nfrom .sku import Sku\nfrom .product import Product, ProductHighlight"),
        ("infrastructure/persistence/in_memory_repositories", "repository", ["InMemoryProductRepository"],
         "from typing import Awaitable, Callable, Optional\nfrom .product import Product\n"
         "from .product_repository import ProductRepository"),
    ]:
        source = read(module)
        items = []
        for node in ast.parse(source).body:
            key = node.targets[0].id if isinstance(node, ast.Assign) else getattr(node, "name", None)
            if key in selected:
                items.append(ast.get_source_segment(source, node))
        assert len(items) == len(selected)
        body = "\n\n\n".join(items)
        if name == "repository":
            body = body.replace("products: Optional[list[Product]] = None", "products: list[Product]")
            body = body.replace("products if products is not None else build_seed_products()", "products")
        yield name, header + "\n\n\n" + body + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT.parent / "globex")
    parser.add_argument("--check", action="store_true")
    opt = parser.parse_args()
    for name, text in sources(opt.repo / "app"):
        path = DEST / (name + ".py")
        if opt.check:
            if path.read_text(encoding="utf8") != text:
                raise SystemExit(f"与 Globex 不一致 {path}")
        else:
            path.write_text(text, encoding="utf8")
