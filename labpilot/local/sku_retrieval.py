"""SKU candidate sources for the common Globex hybrid ranking pipeline."""
from contextlib import closing
from functools import lru_cache
import logging
import os
from pathlib import Path
import re
import sqlite3

from ..globex.bm25 import terms
from ..globex.catalog_search import CatalogSearchUseCase
from ..globex.money import Money
from ..globex.product import Product
from ..globex.repository import InMemoryProductRepository
from ..globex.sku import Sku
from . import shopsim, sku_index
from .sku_lexical import lexical

log = logging.getLogger(__name__)
# Access only on products._worker. Embedded Qdrant owns an exclusive directory lock.
_open = None


async def close_index():
    global _open
    if _open:
        _, index = _open
        _open = None
        await index.close()


async def _index(config, count):
    global _open
    from ..globex.qdrant_product_index import QdrantProductIndex
    key = (config.data_dir.resolve(), config.qdrant_collection)
    if _open and _open[0] == key:
        return _open[1]
    await close_index()
    index = QdrantProductIndex(config)
    try:
        client = index._client
        if not await client.collection_exists(key[1]) or (await client.count(key[1],exact=True)).count != count:
            return None
        _open = key, index
        return index
    finally:
        if not _open:
            await index.close()


async def _vector(path, cache, query, count, depth, diagnostics):
    from .products import LocalEmbedding
    if not cache:
        diagnostics['vector_error'] = 'model_cache_missing'
        return None
    try:
        config = sku_index.settings(path, cache)
        diagnostics['collection'] = config.qdrant_collection
        index = await _index(config, count)
        if index is None:
            diagnostics['vector_error'] = 'collection_missing_or_incomplete'
            return None
        vector = await LocalEmbedding(cache).embed(query)
        return await index.search(vector, depth)
    except Exception as exc:
        diagnostics['vector_error'] = type(exc).__name__
        log.warning("SKU 向量不可用，降级 BM25：%s", type(exc).__name__)
        return None


def _product(row):
    return Product(product_id=row['sku'],canonical_product_id=row['pid'],title=row['title'],
                   category=row['category'].split('›')[-1],description=row['spec'],
                   brand='',origin_country='',source_platform='Taobao',data_provenance=shopsim.SOURCE,
                   skus=[Sku(row['sku'],row['spec'],Money.of(row['cents'],'CNY'),1)])


async def search(path, spec):
    from .products import LocalReranker
    stamp = sku_index.fingerprint(path)
    query = spec.normalized_query
    words = set(terms(query))
    limit = int(os.getenv('RECALL_CANDIDATES','32'))
    # Read past the requested shortlist so budget and explicit options can be checked first.
    depth = max(256, limit, spec.top_k * 8)
    diagnostics = dict(filter_mode='sku_snapshot',depth=depth)
    cache = sku_index.model_cache()
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        count = db.execute('SELECT count(*) FROM variants').fetchone()[0]
        dense = await _vector(path,cache,query,count,depth,diagnostics) if words else None
        sparse = lexical(path, words, depth)
        if sku_index.fingerprint(path) != stamp:
            raise RuntimeError("检索期间商品目录已更换，请重试")
        diagnostics.update(lexical_candidates=len(sparse),vector_candidates=len(dense or []))
        shops, products = {}, {}
        required = {w for w in words if re.fullmatch(r'单盘|双盘|\d{4,}',w)}
        # Restrict named connectors only when this listing has distinct options.
        connectors = words & {"type-c", "nvme", "sata", "usb", "usb-c"}

        @lru_cache(maxsize=512)
        def variant_terms(pid):
            return {t for v in db.execute('SELECT spec FROM variants WHERE pid=?',(pid,)) for t in terms(v[0])}

        def resolve(key, value):
            row = db.execute(f"""SELECT pid, sku, title, category, spec, cents, shop FROM variants v
                JOIN products USING(pid) WHERE v.{key}=?""",(value,)).fetchone()
            if row is None or spec.category and spec.category not in row['category'].split('›'):
                return None
            # Do not substitute a different bay count or numeric option. Numeric models
            # found only in the title (e.g. GPU names) remain searchable.
            if required or connectors:
                tokens = set(terms(row['spec']))
                if (connectors - tokens) & variant_terms(row['pid']):
                    return None
                missing = required - tokens
                if missing and (missing & variant_terms(row['pid']) or missing - set(terms(row['title']))):
                    return None
            sku = row['sku']
            shops[row['pid']] = row['shop']
            if sku not in products:
                products[sku] = _product(row)
            return products[sku]

        bm25 = [(score,p) for i,score in sparse if (p:=resolve('rowid',i))]
        vector = None if dense is None else [(v.score,p) for v in dense if (p:=resolve('sku',v.product_id))]
    use_case = CatalogSearchUseCase(InMemoryProductRepository(list(products.values())),
        reranker=LocalReranker(cache) if cache else None, hybrid_enabled=True, recall_candidates=limit,
        hybrid_lexical_weight=float(os.getenv('HYBRID_LEXICAL_WEIGHT','1')),
        hybrid_vector_weight=float(os.getenv('HYBRID_VECTOR_WEIGHT','1')))
    response = await use_case.rank_hybrid(spec,bm25,vector,diagnostics)
    response['source'] = shopsim.SOURCE
    for card in response['hits']:
        card['product_id'] = card['canonical_product_id']
        card['shop'] = shops[card['product_id']]
    for entry in response['filtered_out']:
        entry['sku_id'] = entry['product_id']
        entry['product_id'] = entry['sku_id'].split('-S')[0]
    return response
