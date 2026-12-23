"""Local catalog adapters. JSONL uses Globex, SQLite uses ShopSimulator."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import lru_cache
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace

from ..domain import ROOT, require
from ..globex.catalog_search import CatalogSearchUseCase
from ..globex.category import _normalize_category
from ..globex.exchange_rate import ExchangeRateTable
from ..globex.index_bootstrap import bootstrap_product_index
from ..globex.product_search_spec import ProductSearchSpec
from ..globex.records import _product_from_record
from ..globex.repository import InMemoryProductRepository
from ..globex.tariff_schedule import TariffSchedule
from ..retrieval import cross_encoder
from .tracing import span
from . import shopsim, sku_retrieval

log = logging.getLogger(__name__)
LIMIT = ProductSearchSpec.top_k
# 本地 Qdrant 使用独占目录，所有入口在同一工作线程内打开和关闭。
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="globex-catalog")


class Results(list):
    def __init__(self, items, diagnostics):
        super().__init__(items)
        self.diagnostics = diagnostics


def _item(card, method):
    sku = next(s for s in card["skus"] if s["sku_id"] == card["default_sku_id"])
    item = dict(product=card["canonical_product_id"] or card["product_id"],
                product_id=card["product_id"], sku=sku["sku_id"], title=card["title"],
                spec=sku["spec"], category=card["category"], reference_cents=round(card["price_major"]*100),
                invoice="未知", method=method)
    if "shop" in card:
        item.update(source=shopsim.SOURCE, shop=card["shop"])
    if "landed_price" in card:
        item["landed_price"] = card["landed_price"]
    return item


@lru_cache(maxsize=2)
def _catalog(path, stamp):
    raw = path.read_bytes()
    products = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        # 兼容仅提供标题和 SKU 的本地商品文件。
        row.setdefault("product_id", row.get("canonical_product_id"))
        for key in ("brand", "category", "origin_country", "description"):
            row.setdefault(key, "")
        products.append(_product_from_record(row))
    return InMemoryProductRepository(products), sha256(raw).hexdigest()


def load_catalog(path):
    stat = path.stat()
    return _catalog(path, (stat.st_mtime_ns, stat.st_size))


@lru_cache(maxsize=2)
def _model_path(cache):
    return next(Path(cache).glob("models--Qdrant--bge-small-zh-v1.5/snapshots/*/model_optimized.onnx"))


@lru_cache(maxsize=2)
def encoder(cache):
    from fastembed import TextEmbedding
    return TextEmbedding(model_name="BAAI/bge-small-zh-v1.5", specific_model_path=str(_model_path(cache).parent),
                         local_files_only=True, threads=2)


class LocalEmbedding:
    def __init__(self, cache):
        self.cache = cache

    async def embed(self, text):
        return next(encoder(self.cache).query_embed(text)).tolist()

    async def embed_batch(self, texts):
        return [v.tolist() for v in encoder(self.cache).embed(texts)]


class LocalReranker:
    def __init__(self, cache):
        self.cache = cache

    async def rerank(self, query, documents):
        ranker = cross_encoder(Path(self.cache))
        return [score for i in range(0, len(documents), 12)
                for score in ranker.score(query, documents[i:i+12])]


def index_settings(digest, cache):
    model = _model_path(cache)
    collection = "globex_" + sha256((digest + model.parent.name).encode()).hexdigest()
    return SimpleNamespace(data_dir=Path(os.getenv("LAB_PRODUCT_INDEX") or ROOT/"data"/"globex-products"),
                           qdrant_collection=collection, qdrant_url=None)


async def _execute(path, spec, lexical_hints=(), bm25_query=None):
    if path.suffix == ".sqlite3":
        return await sku_retrieval.search(path, spec, lexical_hints=lexical_hints, bm25_query=bm25_query)
    await sku_retrieval.close_index()
    repo, digest = load_catalog(path)
    cache = os.getenv("LAB_MODEL_CACHE")
    index = embedder = reranker = None
    try:
        if cache:
            reranker = LocalReranker(cache)
            try:
                from ..globex.qdrant_product_index import QdrantProductIndex
                settings = index_settings(digest, cache)
                collection = settings.qdrant_collection
                index = QdrantProductIndex(settings)
                client = index._client
                ready = (await client.collection_exists(collection) and
                         (await client.count(collection, exact=True)).count == len(await repo.list_all()))
                embedder = LocalEmbedding(cache)
                if not ready and not await bootstrap_product_index(repo, embedder, index):
                    embedder = None
            except Exception as exc:
                log.warning("本地商品索引不可用，交给 Globex 降级：%s", type(exc).__name__)
                embedder = None
        search = CatalogSearchUseCase(
            repo, embedder=embedder, vector_index=index, reranker=reranker,
            hybrid_enabled=os.getenv("HYBRID_RECALL_ENABLED","0") in ("1","true","True"),
            hybrid_lexical_weight=float(os.getenv("HYBRID_LEXICAL_WEIGHT","1")),
            hybrid_vector_weight=float(os.getenv("HYBRID_VECTOR_WEIGHT","1")),
            recall_candidates=int(os.getenv("RECALL_CANDIDATES","32")))
        return await search.execute(spec)
    finally:
        if index is not None:
            await index.close()


def _run(path, spec, lexical_hints=(), bm25_query=None):
    return asyncio.run(_execute(path, spec, lexical_hints, bm25_query))


@span("retrieval.catalog", "retriever")
def catalog_search(path, query, max_yuan=None, category=None, ship_to=None,
                   excluded_material_tags=(), required_material_tags=(), top_k=LIMIT, bm25_query=None):
    require(path.is_file(), "未找到本地商品库，请检查 --catalog 路径")
    require(query.strip() and len(query)<=(256 if path.suffix == ".sqlite3" else 100), "请描述想找的商品或用途")
    require(not ship_to or ship_to in TariffSchedule(ExchangeRateTable()).supported_destinations(),
            "暂不支持该收货目的地")
    hints = ()
    if path.suffix == ".sqlite3":
        require(not ship_to, "淘宝快照缺少配送信息，无法核实收货目的地")
        query = query.strip()
        if shopsim.IDENTIFIER.search(shopsim.normalize_query(query)):
            return Results(*shopsim.exact(path, query, max_yuan, top_k))
        # Category and desired materials are search hints, never exclusion rules.
        hints = [shopsim.normalize_query(t) for t in (category, *required_material_tags) if t]
        category = None
        required_material_tags = excluded_material_tags = ()
    else:
        category = _normalize_category(category,query)
    spec = ProductSearchSpec(normalized_query=query, category=category,
                             price_max_major=max_yuan, ship_to=ship_to, top_k=top_k,
                             excluded_material_tags=excluded_material_tags,
                             required_material_tags=required_material_tags)
    response = _worker.submit(copy_context().run, _run, path, spec, hints, bm25_query).result()
    return Results((_item(card, response["recall_strategy"]) for card in response["hits"]),
                   {k:v for k,v in response.items() if k != "hits"})
