"""可选全本地混合召回。只按最新制度版本建内存索引，不联网下载模型。"""

from functools import lru_cache
import logging
import os
from pathlib import Path
from threading import RLock

from .domain import digest

_lock = RLock()
_index = None


class CrossEncoder:
    """共享本地重排模型，避免为每条检索链重复加载权重。"""
    def __init__(self, cache):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        rank = next(cache.glob("models--Xenova--bge-reranker-base/snapshots/*/onnx/model_int8.onnx"))
        self.tokenizer = Tokenizer.from_file(str(rank.parents[1] / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
        opt = ort.SessionOptions()
        opt.intra_op_num_threads = 2
        self.session = ort.InferenceSession(
            str(rank), sess_options=opt, providers=["CPUExecutionProvider"]
        )

    def score(self, query, texts):
        import numpy as np
        enc = self.tokenizer.encode_batch([(query, text) for text in texts])
        logits = self.session.run(
            None, {"input_ids": np.array([t.ids for t in enc], dtype=np.int64),
                   "attention_mask": np.array([t.attention_mask for t in enc], dtype=np.int64)}
        )[0].reshape(-1)
        if len(logits) != len(texts) or not np.isfinite(logits).all():
            raise ValueError("重排分数必须与候选等长且有限")
        return logits.tolist()


@lru_cache(maxsize=1)
def cross_encoder(cache):
    return CrossEncoder(cache)


class LocalIndex:
    def __init__(self, cache):
        from qdrant_client import QdrantClient
        from .local.products import encoder

        self.encoder = encoder(str(cache))
        self.reranker = cross_encoder(cache)
        self.client = QdrantClient(":memory:")
        self.signature = None

    def query(self, hits, query, limit):
        from qdrant_client import models

        texts = [h["text"] for h in hits]
        signature = digest(repr(texts).encode())
        if self.signature != signature:
            self.signature = None
            self.client.delete_collection("rules")
            self.client.create_collection(
                "rules",
                vectors_config=models.VectorParams(size=512, distance=models.Distance.COSINE),
            )
            for offset in range(0, len(texts), 32):
                batch = self.encoder.embed(texts[offset : offset + 32])
                self.client.upsert(
                    "rules",
                    [
                        models.PointStruct(id=offset + i, vector=v.tolist())
                        for i, v in enumerate(batch)
                    ],
                )
            self.signature = signature
        vector = next(self.encoder.query_embed(query))
        dense = self.client.query_points("rules", query=vector.tolist(), limit=12).points
        sparse = sorted(
            (i for i, h in enumerate(hits) if h["score"] > 0),
            key=lambda i: -hits[i]["score"],
        )[:12]
        rrf = {}
        for ranking in (sparse, [p.id for p in dense]):
            for n, k in enumerate(ranking, 1):
                rrf[k] = rrf.get(k, 0) + 1 / (60 + n)
        candidates = sorted(rrf, key=rrf.get, reverse=True)[:8]
        logits = self.reranker.score(query, [texts[i] for i in candidates])
        out = []
        for i, score in zip(candidates, logits):
            if hits[i]["score"] > 0 or score > 0:
                out.append(
                    dict(
                        hits[i],
                        method="BM25 + BGE · RRF 重排",
                        rrf=round(rrf[i], 5),
                        rerank=round(float(score), 4),
                    )
                )
        return sorted(out, key=lambda h: -h["rerank"])[:limit]


def rank(hits, query, limit):
    global _index
    path = os.getenv("LAB_MODEL_CACHE")
    if path and hits and query.strip():
        with _lock:
            try:
                if _index is None:
                    _index = LocalIndex(Path(path))
                return _index.query(hits, query, limit)
            except Exception as err:  # noqa: BLE001 - 可选向量组件异常时继续提供本地关键词检索
                logging.getLogger(__name__).warning(
                    "混合检索不可用，降级 BM25 (%s)", type(err).__name__
                )
    return sorted((h for h in hits if h["score"] > 0), key=lambda h: -h["score"])[:limit]
