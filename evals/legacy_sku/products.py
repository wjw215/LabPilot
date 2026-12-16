"""商品检索。两个召回器共享报价快照，查询文本只用于检索和相关性判断。"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
import json
import logging
import math
import os
from pathlib import Path
from hashlib import sha256
from unicodedata import normalize

from labpilot.domain import require
from labpilot.retrieval import cross_encoder
from labpilot.local.history import matches_fields, norm
from contextvars import copy_context
from labpilot.local.tracing import span
from .ranking import bm25_rank, reciprocal_rank_fusion

LIMIT = 6
RECALL_SIZE = 32
log = logging.getLogger(__name__)



@dataclass(frozen=True)
class Candidate:
    item: dict
    text: str
    fields: tuple[str, ...]
    currency: str = "CNY"
    stock: int = 1

    @property
    def product_id(self):
        return self.item["sku"]

    def searchable_text(self):
        return self.text


class Results(list):
    """保留旧工具的列表协议。空结果也能区分无库存、相关性不足和模型异常。"""
    def __init__(self, items, diagnostics):
        super().__init__(items)
        self.diagnostics = diagnostics


def _model_path(cache):
    return next(Path(cache).glob("models--Qdrant--bge-small-zh-v1.5/snapshots/*/model_optimized.onnx"))


@lru_cache(maxsize=2)
def embedding_id(cache):
    path = _model_path(cache)
    return ("bge-small-zh-v1.5", path.parent.name, sha256(path.read_bytes()).hexdigest())


@lru_cache(maxsize=2)
def encoder(cache):
    from fastembed import TextEmbedding
    model = _model_path(cache)
    return TextEmbedding(model_name="BAAI/bge-small-zh-v1.5",specific_model_path=str(model.parent),
                         local_files_only=True,threads=2)


def vectors(cache, texts):
    import numpy as np
    matrix = np.stack(list(encoder(cache).embed(texts)))
    lengths = np.linalg.norm(matrix, axis=1, keepdims=True)
    if len(matrix)!=len(texts) or not np.isfinite(matrix).all() or (lengths<=0).any():
        raise ValueError("商品向量无效")
    return matrix / lengths


@span("retrieval.embedding", "retriever")
def _dense(cache, selection, eligible, query):
    from . import product_index
    import numpy as np

    vec = next(encoder(cache).query_embed(query))
    length = np.linalg.norm(vec)
    if not np.isfinite(length) or length <= 0:
        raise ValueError("查询向量无效")
    hits = product_index.search(selection, embedding_id(cache),
                                lambda texts: vectors(cache, texts), vec / length, RECALL_SIZE)
    allowed = dict(eligible)
    ranked = []
    for hit in hits:
        candidate = allowed.get(hit.id)
        if candidate is None or hit.payload["sku"] != candidate.product_id:
            raise ValueError("向量索引与当前商品约束不一致")
        ranked.append((float(hit.score), candidate))
    if len(ranked) != min(RECALL_SIZE, len(eligible)):
        raise ValueError("向量召回不完整")
    return sorted(ranked, key=lambda pair: (-pair[0], pair[1].product_id))


def _literal(text):
    return "".join(normalize("NFKC",text).casefold().split())


def _contains(field, spec):
    """规格中数字有边界，65W 不能命中 165W，1.5 不能命中 11.5。"""
    start = field.find(spec)
    while start >= 0:
        end = start+len(spec)
        left = field[start-1] if start else ""
        right = field[end:end+1]
        if not (spec[0].isdigit() and (left.isdigit() or left==".")) and not (
            spec[-1].isdigit() and (right.isdigit() or right==".")):
            return True
        start = field.find(spec,start+1)
    return False


def _offers(path):
    with path.open(encoding="utf8") as f:
        for line in f:
            row = json.loads(line)
            model = row.get("model_spec") or ""
            if isinstance(model,dict):
                model = " ".join(f"{k} {v}" for k,v in model.items())
            title = row["title"]
            for sku in row["skus"]:
                item = dict(product=row["canonical_product_id"],sku=sku["sku_id"],title=title,
                            spec=sku["spec"],reference_cents=int(Decimal(str(sku["price_major"]))*100),
                            invoice="未知")
                # 同一变体的属性不能由另一变体补齐。
                fields = (title,sku["spec"],model)
                text = " ".join(dict.fromkeys(x for x in (*fields,(row.get("description") or "")[:180]) if x))
                yield Candidate(item,text,fields,sku["currency"],sku["stock"])


class Catalog:
    """All SKUs, including unavailable offers. Only identical variants compete on price."""
    def __init__(self, offers):
        self.offers = tuple(offers)
        self.fields = [tuple(_literal(f) for f in c.fields) for c in self.offers]
        self.vocabulary = set(f for fields in self.fields for f in fields)
        self.duplicates = set()
        cheapest = {}
        digest = sha256(b"labpilot-sku-payload-v1")
        for i, c in enumerate(self.offers):
            digest.update(json.dumps([c.item, c.text, c.fields, c.currency, c.stock],
                                     ensure_ascii=False, sort_keys=True).encode())
            if c.currency != "CNY" or c.stock <= 0:
                continue
            key = c.item["product"], c.fields
            prev = cheapest.get(key)
            if prev is not None:
                if self.offers[prev].item["reference_cents"] <= c.item["reference_cents"]:
                    self.duplicates.add(i)
                    continue
                self.duplicates.add(prev)
            cheapest[key] = i
        self.signature = digest.hexdigest()
        self.available = tuple(cheapest.values())

    def matching_fields(self, spec):
        return sorted(f for f in self.vocabulary if _contains(f, spec))

    def payload(self, i):
        c = self.offers[i]
        return dict(sku=c.product_id, product=c.item["product"], price_cents=c.item["reference_cents"],
                    currency=c.currency, stock=c.stock, duplicate=i in self.duplicates,
                    title_norm=self.fields[i][0], spec_fields=list(self.fields[i]))


@dataclass(frozen=True)
class Selection:
    catalog: Catalog
    budget: int | None
    product_type: str
    specs: tuple[str, ...]


def _eligible(offers, budget, product_type, specs):
    catalog = offers if isinstance(offers, Catalog) else Catalog(offers)
    selection = Selection(catalog, None if budget is None else math.floor(budget),
                          _literal(product_type or ""), tuple(_literal(s) for s in specs))
    require(all(selection.specs), "必备规格不能为空")
    eligible = []
    for i in catalog.available:
        c = catalog.offers[i]
        if selection.budget is not None and c.item["reference_cents"] > selection.budget:
            continue
        fields = catalog.fields[i]
        if selection.product_type not in fields[0]:
            continue
        if any(not any(_contains(field, spec) for field in fields) for spec in selection.specs):
            continue
        eligible.append((i, c))
    return selection, eligible


@lru_cache(maxsize=2)
def _catalog(path, stamp):
    return Catalog(_offers(path))


def load_catalog(path):
    stat = path.stat()
    return _catalog(path.resolve(), (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))


@span("retrieval.rerank", "retriever")
def _rerank(cache,query,ranking):
    reranker = cross_encoder(Path(cache))
    scores=[]
    for start in range(0,len(ranking),12):
        batch=ranking[start:start+12]
        scores.extend(reranker.score(query,[c.text for _,c in batch]))
    if len(scores)!=len(ranking) or not all(math.isfinite(score) for score in scores):
        raise ValueError("精排结果异常")
    return sorted(((score,c) for score,(_,c) in zip(scores,ranking)),key=lambda pair:-pair[0])


def _search(selection,eligible,query,diagnostics):
    cache=os.environ.get("LAB_MODEL_CACHE")
    items=[c for _,c in eligible]
    dense=[]
    if cache:
        with ThreadPoolExecutor(max_workers=1) as pool:
            worker=pool.submit(copy_context().run,_dense,cache,selection,eligible,query)
            sparse=bm25_rank(query,items)[:RECALL_SIZE]
            try:
                dense=worker.result()
                diagnostics["vector_backend"]="qdrant"
            except Exception as exc:
                diagnostics["dense_error"]=type(exc).__name__
                log.warning("商品向量召回失败，保留词法召回 (%s)",type(exc).__name__)
    else:
        sparse=bm25_rank(query,items)[:RECALL_SIZE]
    ranked=reciprocal_rank_fusion(sparse,dense) if dense else sparse
    diagnostics.update(sparse=len(sparse),dense=len(dense),fused=len(ranked),reranked=False)
    if ranked and cache:
        try:
            ranked=_rerank(cache,query,ranked)
            diagnostics["reranked"]=True
        except Exception as exc:
            diagnostics["rerank_error"]=type(exc).__name__
            log.warning("商品重排失败，保留原召回顺序 (%s)",type(exc).__name__)
    return ranked


@span("retrieval.catalog", "retriever")
def catalog_search(path, query, max_yuan=None, product_type=None, required_specs=(), *, legacy_filter=True):
    require(path.is_file(),"未找到本地商品库，请指定 catalog-v3.jsonl")
    query=query.strip()
    require(bool(norm(query)) and len(query)<=100,"请描述想找的商品或用途")
    budget=None if max_yuan is None else Decimal(str(max_yuan))*100
    offers=load_catalog(path)
    selection,eligible=_eligible(offers,budget,product_type,required_specs)
    info=dict(eligible=len(eligible),reranked=False)
    if not eligible:
        return Results([],info)
    ranked=_search(selection,eligible,query,info)
    method="BM25 + BGE · RRF" if info.get("dense") else "BM25"
    if info["reranked"]:
        method+=" · Cross-Encoder"
    # 旧调用若只给品名和预算，不因超预算改推缺规格的近似款。
    # 词法降级时也优先用目录字段排除仅命中描述片段的商品。
    # 开放需求没有可直接核实的品名时，两路的候选都交给相关性排序。
    direct=set()
    if legacy_filter and not product_type and not required_specs and (budget is not None or not info["reranked"]):
        key=norm(query)
        direct={c.product_id for c in offers.offers if c.currency=="CNY" and c.stock>0 and matches_fields(key,tuple(norm(f) for f in c.fields))}
        if direct and not any(c.product_id in direct for _,c in eligible):
            info["reason"]="direct_offers_over_budget"
            return Results([],info)
    # 与 Globex 一致，按排序顺序保留每个型号的首次命中。
    winners=[]
    seen=set()
    for _,c in ranked:
        if direct and c.product_id not in direct:
            continue
        key=c.item["product"]
        if key in seen:
            continue
        seen.add(key)
        winners.append(dict(c.item,method=method))
        if len(winners)==LIMIT:
            break
    return Results(winners,info)
