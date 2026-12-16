"""Local Qdrant collection for a complete, immutable SKU catalog snapshot."""
import atexit
from hashlib import sha256
import os
from pathlib import Path
from threading import Lock

from qdrant_client import QdrantClient, models

from labpilot.domain import ROOT

# Qdrant local owns an exclusive directory lock. Serialize queries, writes and close
# because the web server dispatches reads on different worker threads.
_lock = Lock()
_client = None
_location = None
_active = None


def _open():
    global _client, _location, _active
    location = os.getenv("LAB_PRODUCT_INDEX") or str(ROOT / "data" / "product-index")
    if _client is None or location != _location:
        if _client is not None:
            _client.close()
        _active = _client = None
        if location == ":memory:":
            _client = QdrantClient(":memory:")
        else:
            folder = Path(location).expanduser().resolve()
            folder.mkdir(parents=True, exist_ok=True)
            _client = QdrantClient(path=str(folder), force_disable_check_same_thread=True)
        _location = location
    return _client


@atexit.register
def close():
    global _client, _active
    with _lock:
        if _client is not None:
            _client.close()
        _client = _active = None


def _collection(client, catalog, model_id, embed):
    global _active
    identity = (catalog.signature, model_id)
    name = "labpilot_sku_" + sha256(repr(identity).encode()).hexdigest()
    if _active == identity:
        return name
    size = len(catalog.offers)
    exists = client.collection_exists(name)
    if not exists or client.count(name, exact=True).count != size:
        # A partial collection from an interrupted build must never serve queries.
        if exists:
            client.delete_collection(name)
        texts = tuple(dict.fromkeys(c.text for c in catalog.offers))
        vectors = embed(texts)
        by_text = dict(zip(texts, vectors, strict=True))
        client.create_collection(name, vectors_config=models.VectorParams(
            size=len(vectors[0]), distance=models.Distance.COSINE))
        for start in range(0, size, 128):
            batch = [
                models.PointStruct(id=i, vector=by_text[c.text].tolist(), payload=catalog.payload(i))
                for i, c in enumerate(catalog.offers[start:start+128], start)
            ]
            client.upsert(name, points=batch, wait=True)
        if client.count(name, exact=True).count != size:
            raise RuntimeError("商品索引未完整写入")
    _active = identity
    return name


def payload_filter(selection):
    def match(key, value):
        return models.FieldCondition(key=key, match=models.MatchValue(value=value))

    must = [
        match("currency", "CNY"),
        models.FieldCondition(key="stock", range=models.Range(gt=0)),
        match("duplicate", False),
    ]
    if selection.budget is not None:
        must.append(models.FieldCondition(key="price_cents", range=models.Range(lte=selection.budget)))
    if selection.product_type:
        must.append(models.FieldCondition(key="title_norm",
                                          match=models.MatchText(text=selection.product_type)))
    for spec in selection.specs:
        # MatchText is literal on unindexed local fields. Numeric specifications
        # require complete digit boundaries (65W must not match 165W).
        if any(ch.isdigit() for ch in spec):
            values = selection.catalog.matching_fields(spec)
            condition = models.MatchAny(any=values)
        else:
            condition = models.MatchText(text=spec)
        must.append(models.FieldCondition(key="spec_fields", match=condition))
    return models.Filter(must=must)


def search(selection, model_id, embed, query_vector, limit):
    with _lock:
        client = _open()
        name = _collection(client, selection.catalog, model_id, embed)
        return client.query_points(
            name, query=query_vector.tolist(), query_filter=payload_filter(selection),
            limit=limit, with_payload=["sku"], with_vectors=False,
        ).points
