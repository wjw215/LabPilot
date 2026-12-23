"""Paired recall experiment. Never use test queries for development."""
import argparse
import asyncio
from collections import defaultdict
from contextlib import closing
import gzip
import hashlib
import json
from pathlib import Path
import random
import sqlite3
from unittest.mock import patch

from labpilot.globex import catalog_search
from labpilot.globex.product_search_spec import ProductSearchSpec
from labpilot.local import shopsim, sku_retrieval as sku, products
from .shopsim_rules import keywords
from .shopsim import FIXTURE


def split(gold, variants, original, size=200):
    rng = random.Random(20261222)
    eligible = {i for i, x in enumerate(gold)
                if variants.get("P"+x["asin"], set()).intersection(x["instructions"][0]["options"])}
    by_category = defaultdict(list)
    for i in sorted(eligible - set(original)):
        by_category[gold[i]["category"]].append(i)
    dev = list(original)
    groups = list(by_category.values())
    rng.shuffle(groups)
    for group in groups:
        rng.shuffle(group)
    if len(set(dev)) != len(dev) or not len(dev) <= size <= len(dev)+sum(map(len,groups)):
        raise ValueError("invalid development split")
    while len(dev) < size:
        for group in groups:
            if group:
                dev.append(group.pop())
            if len(dev) == size:
                break
    test = sorted(eligible - set(dev))
    if {gold[i]["asin"] for i in dev} & {gold[i]["asin"] for i in test}:
        raise ValueError("target product overlap")
    return dict(dev=dev, test=test, unavailable_specs=sorted(set(dev)-eligible))


async def evaluate(gold, ids, caps, out):
    # Observe actual inputs to fusion, skipping only the downstream neural rerank.
    original = catalog_search.reciprocal_rank_fusion
    vector = sku._vector
    captured = {}
    async def shared_vector(path, cache, text, count, depth, diagnostics):
        if text != query:
            raise ValueError("dense input changed")
        if not dense:
            hits = await vector(path, cache, text, count, depth, diagnostics)
            if not hits:
                raise RuntimeError(diagnostics)
            dense.extend(hits)
        return dense

    def observe(left, right, **kw):
        merged = original(left, right, **kw)
        if merged:
            captured.update(bm25=left, vector=right, pool=merged)
        return merged

    def ranks(items):
        return [next((j for j, (_,p) in enumerate(items,1)
                      if p.canonical_product_id == pid and (not strict or p.description in expected)),0)
                for strict in (False,True)]

    rows = []
    try:
        with patch.object(sku, "_vector", shared_vector), patch.object(products, "LocalReranker", return_value=None), \
                patch.object(catalog_search, "reciprocal_rank_fusion", observe):
            for i in ids:
                task=gold[i]["instructions"][0]
                query=task["instruction"].strip()
                expected=task["options"]
                pid="P"+gold[i]["asin"]
                if not 0 < len(query) <= 256 or shopsim.IDENTIFIER.search(shopsim.normalize_query(query)):
                    raise ValueError(f"unsupported catalog query {i}")
                spec=ProductSearchSpec(query,price_max_major=caps.get(i))
                dense=[]
                row=dict(index=i, query=query, keywords=keywords(query), max_yuan=caps.get(i))
                for name in ("raw","dual"):
                    captured.clear()
                    response=await sku.search(shopsim.DEFAULT,spec,bm25_query=row["keywords"] if name=="dual" else None)
                    assert response["recall_strategy"]=="hybrid_only" and captured
                    row[name]={k:ranks(v) for k,v in captured.items()}
                    top=response["hits"]
                    row[name]["rrf5"]=[next((n for n,h in enumerate(top,1) if h["product_id"]==pid and
                        (not strict or next(s["spec"] for s in h["skus"] if s["sku_id"]==h["default_sku_id"]) in expected)),0)
                        for strict in (False,True)]
                assert row["raw"]["vector"]==row["dual"]["vector"]
                rows.append(row)
                if len(rows)%25==0:
                    print(len(rows),flush=True)
    finally:
        await sku.close_index()
    out.write_text(json.dumps(rows,ensure_ascii=False,indent=2)+"\n")
    return rows


def run(archive, out):
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=shopsim.DIGEST:
        raise ValueError("unexpected Fine version")
    with gzip.open(archive) as f:
        gold=[x for x in json.load(f) if x["tag"]=="eval"]
    variants=defaultdict(set)
    with closing(sqlite3.connect(shopsim.DEFAULT.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        for pid,spec in db.execute("SELECT pid,spec FROM variants"):
            variants[pid].add(spec)
    caps={i:cap for i,_,cap in json.loads(FIXTURE.read_text())}
    groups=split(gold,variants,caps)
    out.mkdir(parents=True,exist_ok=True)
    (out/"split.json").write_text(json.dumps(groups,indent=2)+"\n")
    print({k:len(v) for k,v in groups.items()},flush=True)
    rows=asyncio.run(evaluate(gold,groups["dev"],caps,out/"dev.json"))
    summarize(rows, groups["unavailable_specs"])


def summarize(rows, unavailable):
    valid = [r for r in rows if r["index"] not in unavailable]
    print("denominators", len(rows), len(valid))
    for name in ("raw", "dual"):
        for stage in ("bm25", "vector", "pool", "rrf5"):
            print(name, stage, sum(bool(r[name][stage][0]) for r in rows),
                  sum(bool(r[name][stage][1]) for r in valid))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("archive",type=Path)
    parser.add_argument("--out",type=Path,default=Path("evals/runs/shopsim-dual"))
    args=parser.parse_args()
    run(args.archive,args.out)
