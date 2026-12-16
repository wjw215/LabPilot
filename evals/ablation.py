"""Paired product ranking ablation, before UI cutoffs or literal-match guards."""
import argparse
import hashlib
import json
import math
import os
import platform
import statistics
from decimal import Decimal
from pathlib import Path
from time import perf_counter

from .legacy_sku import products as p
from .suites import CATALOG, DATA, scores
from .legacy_sku.fixtures import product_cases

METHODS = ("bm25", "embedding", "rrf", "rerank")
METRICS = ("recall", "precision", "mrr", "ndcg", "hit1", "hit6", "pool_recall")


def timed(fn, *args):
    start = perf_counter()
    result = fn(*args)
    return result, (perf_counter() - start) * 1000


def rankings(cache, offers, query, max_yuan):
    budget = None if max_yuan is None else Decimal(str(max_yuan)) * 100
    selection, eligible = p._eligible(offers, budget, None, ())
    if not eligible:
        return 0, {m: ([], 0.) for m in METHODS}
    items = [c for _, c in eligible]
    sparse, a = timed(p.bm25_rank, query, items)
    sparse = sparse[:p.RECALL_SIZE]
    dense, b = timed(p._dense, cache, selection, eligible, query)
    if len(dense) != min(len(items), p.RECALL_SIZE):
        raise ValueError("向量召回不完整")
    fused, c = timed(p.reciprocal_rank_fusion, sparse, dense)
    ranked, d = timed(p._rerank, cache, query, fused)
    ids = lambda pairs: {item.product_id for _, item in pairs}
    if (ids(fused) != ids(sparse) | ids(dense) or ids(ranked) != ids(fused)
            or len(fused) != len(ids(fused)) or len(ranked) != len(fused)):
        raise ValueError("候选池不一致")
    return len(items), dict(bm25=(sparse, a), embedding=(dense, b),
                            rrf=(fused, a+b+c), rerank=(ranked, a+b+c+d))


def evaluate(pairs, ms, gold):
    pool = list(dict.fromkeys(c.item["product"] for _, c in pairs))
    top = pool[:p.LIMIT]
    result = dict(found=top, ms=ms, pool_size=len(pool),
                  candidates=[[c.product_id, c.item["product"], float(s)] for s,c in pairs])
    if gold:
        result.update(scores(top, gold, p.LIMIT),
                      hit1=int(bool(set(top[:1]) & set(gold))),
                      hit6=int(bool(set(top) & set(gold))),
                      pool_recall=len(set(pool) & set(gold))/len(set(gold)))
    return result


def summary(rows):
    positives = [r for r in rows if r["gold"]]
    negatives = [r for r in rows if not r["gold"]]
    groups = {"all": positives}
    for row in positives:
        groups.setdefault(row["group"], []).append(row)
    out = {}
    for name, group in groups.items():
        if not group:
            continue
        out[name] = {"n": len(group)}
        for method in METHODS:
            results = [r["results"][method] for r in group]
            times = sorted(x["ms"] for x in results)
            out[name][method] = dict(
                **{m: statistics.mean(x[m] for x in results) for m in METRICS},
                p50_ms=statistics.median(times), p95_ms=times[math.ceil(.95*len(times))-1])
    out["negative"] = dict(n=len(negatives), **{
        m: sum(not r["results"][m]["found"] for r in negatives) for m in METHODS})
    return out


def run(cache, dest):
    cases = [r for r, _ in product_cases()]
    offers = p.load_catalog(CATALOG)
    paths = [CATALOG, DATA/"globex.jsonl", DATA/"lab.jsonl"]
    info = dict(sha256={f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in paths},
                arch=platform.machine(), python=platform.python_version(),
                k=p.LIMIT, branch_limit=p.RECALL_SIZE, eligible_skus=len(offers.available),
                indexed_skus=len(offers.offers), vector_backend="qdrant",
                models=["bge-small-zh-v1.5", "bge-reranker-base"])
    skipped = [r for r in cases if r.get("skip")]
    rows = []
    print("Warm-up", info, flush=True)
    rankings(cache, offers, "办公用品", None)
    for row in cases:
        if row.get("skip"):
            continue
        count, runs = rankings(cache, offers, row["query"].strip(), row["budget"])
        results = {m: evaluate(*runs[m], row["gold"]) for m in METHODS}
        rows.append(dict(row, eligible=count, results=results))
        if len(rows)%10 == 0:
            print(len(rows), "/", len(cases)-len(skipped), flush=True)
    report = dict(config=info, summary=summary(rows), skipped=skipped, rows=rows)
    dest.parent.mkdir(exist_ok=True, parents=True)
    dest.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False), encoding="utf8")
    print(json.dumps(report["summary"]["all"], indent=2), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("evals/runs/four-way/results.json"))
    parser.add_argument("--cache", type=Path, default=os.getenv("LAB_MODEL_CACHE") or "../globex/.cache/retrieval-models")
    args = parser.parse_args()
    if not args.cache.is_dir():
        parser.error("请设置 LAB_MODEL_CACHE 或 --cache 指向已下载的两个 BGE 模型目录")
    run(str(args.cache.resolve()), args.output)
