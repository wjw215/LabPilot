"""Workspace-local Qdrant index. SQLite owns revocation and the retry queue."""
from contextlib import closing
import json
import logging
import sqlite3
import unicodedata
from threading import Lock

from .sku_index import model_cache

log = logging.getLogger(__name__)
COLLECTION = "reasoning_memory"
# Pilot cutoff for the local BGE model on short Chinese procurement queries.
MIN_SCORE = 0.53
_lock = Lock()


def _embed(texts, *, query=False):
    from .products import encoder
    cache = model_cache()
    if not cache:
        raise RuntimeError("未安装本地BGE")
    model = encoder(cache)
    # Tokenize Chinese and ASCII punctuation consistently on both sides.
    texts = [unicodedata.normalize("NFKC", text).replace(",", "，").replace("?", "？") for text in texts]
    vectors = model.query_embed(texts[0]) if query else model.embed(texts)
    return [vector.tolist() for vector in vectors]


def _update(db, client):
    from qdrant_client import models
    if not client.collection_exists(COLLECTION):
        with db:
            db.execute("INSERT OR REPLACE INTO pending_vectors(point) SELECT DISTINCT point FROM lessons")
        client.create_collection(COLLECTION, vectors_config=models.VectorParams(
            size=512, distance=models.Distance.COSINE))
    # Use sequence IDs, not point IDs, to acknowledge exactly the revisions we saw.
    rows = db.execute("""SELECT seq,point,(SELECT body FROM lessons WHERE point=p.point
                          ORDER BY rowid LIMIT 1) FROM pending_vectors p ORDER BY seq""").fetchall()
    removed = [point for _,point,body in rows if body is None]
    if removed:
        client.delete(COLLECTION, points_selector=models.PointIdsList(points=removed))
    present = [(point,json.loads(body)) for _,point,body in rows if body]
    if present:
        texts = [item["description"]+item["title"] for _,item in present]
        vectors = _embed(texts)
        client.upsert(COLLECTION, points=[models.PointStruct(id=point,vector=vector)
                      for (point,_),vector in zip(present,vectors,strict=True)])
    if rows:
        with db:
            db.executemany("DELETE FROM pending_vectors WHERE seq=?",[(seq,) for seq,_,_ in rows])


def _run(path, text=None):
    with closing(sqlite3.connect(path, timeout=1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='lessons'").fetchone():
            return []
        if not db.execute("SELECT 1 FROM pending_vectors LIMIT 1").fetchone():
            if not text or not db.execute("SELECT 1 FROM lessons LIMIT 1").fetchone():
                return []
        from qdrant_client import QdrantClient
        # A separate directory avoids locking the large product collection. Qdrant
        # holds its local file lock only for this operation, never during LLM calls.
        with _lock, closing(QdrantClient(path=str(path.with_suffix(".qdrant")))) as client:
            _update(db,client)
            if not text or not db.execute("SELECT 1 FROM lessons LIMIT 1").fetchone():
                return []
            points = client.query_points(COLLECTION,query=_embed([text],query=True)[0],
                                         limit=1,score_threshold=MIN_SCORE).points
            # Never trust a stale point, even when undo races a retrieval.
            result = []
            for point in points:
                row = db.execute("SELECT body FROM lessons WHERE point=? ORDER BY rowid LIMIT 1",
                                 (point.id,)).fetchone()
                if row:
                    result.append(row[0])
            return result


def sync(path):
    try:
        _run(path)
    except Exception as exc:
        log.warning("经验向量更新待重试：%s",type(exc).__name__)


def search(path, text):
    return _run(path,text)
