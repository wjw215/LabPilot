"""直接调用同级 Globex 仓库作对照。仅使用合成商品和本地模型。"""
import asyncio
import os
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT.parent / "globex")]
sys.path.extend(str(p) for p in (ROOT / ".venv/lib").glob("python*/site-packages"))

from app.application.tools.product_search_tool import _normalize_category
from app.application.usecases.catalog_search import CatalogSearchUseCase
from app.domain.catalog.product_search_spec import ProductSearchSpec
from app.infrastructure.persistence.in_memory_repositories import InMemoryProductRepository
from app.infrastructure.vector.qdrant_product_index import QdrantProductIndex
from labpilot.local import products as lp
from labpilot.local.tools import CATALOG
from evals.suites import product_cases

repo = InMemoryProductRepository()


async def compare(row, hybrid, cache):
    q = row["query"]
    params = dict(ship_to=row.get("ship_to"), excluded_material_tags=row.get("excluded_material_tags", []),
                  required_material_tags=row.get("required_material_tags", []))
    spec = ProductSearchSpec(normalized_query=q, category=_normalize_category(None,q),
                             price_max_major=row["budget"], **params)
    actual = lp.catalog_search(CATALOG, q, row["budget"], **params)
    index = embedder = reranker = None
    if cache:
        settings = lp.index_settings(lp.load_catalog(CATALOG)[1],cache)
        index = QdrantProductIndex(SimpleNamespace(**vars(settings)))
        embedder,reranker = lp.LocalEmbedding(cache),lp.LocalReranker(cache)
    try:
        result = await CatalogSearchUseCase(repo, embedder, index, reranker, hybrid_enabled=hybrid).execute(spec)
    finally:
        if index:
            await index.close()
    if cache and result["recall_strategy"] not in ("exact_id_lookup","hybrid_rerank","embedding_rerank"):
        raise RuntimeError(result["recall_strategy"])
    expected = [(c["product_id"], c["default_sku_id"], round(c["price_major"]*100)) for c in result.pop("hits")]
    observed = [(c["product_id"], c["sku"], c["reference_cents"]) for c in actual]
    assert expected == observed, (q,expected,observed)
    assert actual.diagnostics == result, (q,result,actual.diagnostics)


async def main():
    cache = os.environ.pop("LAB_MODEL_CACHE",None)
    rows = [r for r,_ in product_cases()]
    rows.append(dict(query="P1001-S1",budget=None))
    for models in ([None,cache] if cache else [None]):
        if models:
            os.environ["LAB_MODEL_CACHE"]=models
        for hybrid in (False,True):
            os.environ["HYBRID_RECALL_ENABLED"]=str(int(hybrid))
            cases = rows if not models else [r for r in rows if r.get("id") in
                     {"gx-02","gx-53","gx-56","lab-03","lab-09"} or "id" not in r]
            for row in cases:
                await compare(row,hybrid,models)
            print("models",bool(models),"hybrid",hybrid,"matched",len(cases),flush=True)


if __name__=="__main__":
    asyncio.run(main())
