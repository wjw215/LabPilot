"""Replay the same 58 hand-written tool calls against a local Fine snapshot."""
import argparse
from collections import Counter
from contextlib import closing
import gzip
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import statistics
import time

from labpilot.local import experience, shopsim
from labpilot.local.products import catalog_search

FIXTURE = Path(__file__).with_name("fixtures") / "shopsim_keywords.json"


def summary(rows):
    count = len(rows)
    return dict(n=count, strategies=dict(Counter(r["method"] for r in rows)),
                hit1=sum(r["rank"]==1 for r in rows),
                hit3=sum(0<r["rank"]<=3 for r in rows),
                hit5=sum(bool(r["rank"]) for r in rows),
                sku1=sum(r["sku_rank"]==1 for r in rows),
                sku5=sum(bool(r["sku_rank"]) for r in rows),
                empty=sum(not r["skus"] for r in rows),
                over_budget=sum(r["over_budget"] for r in rows),
                mrr5=round(statistics.mean(1/r["rank"] if r["rank"] else 0 for r in rows),4),
                ndcg5=round(statistics.mean(1/math.log2(1+r["rank"]) if r["rank"] else 0 for r in rows),4),
                p50_ms=round(statistics.median(r["ms"] for r in rows),1),
                p95_ms=round(sorted(r["ms"] for r in rows)[math.ceil(.95*count)-1],1))


def run(args):
    if hashlib.sha256(args.archive.read_bytes()).hexdigest()!=shopsim.DIGEST:
        raise ValueError("Fine version mismatch")
    with gzip.open(args.archive) as stream:
        gold=[row for row in json.load(stream) if row['tag']=='eval']
    fixture=json.loads(FIXTURE.read_text())
    rows=[]
    with closing(sqlite3.connect(args.catalog.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        for i,q,cap in fixture:
            target="P"+gold[i]["asin"]
            expected=gold[i]["instructions"][0]["options"]
            start=time.perf_counter()
            hits=catalog_search(args.catalog,q,max_yuan=cap,top_k=5)
            method=hits.diagnostics["recall_strategy"]
            if method!="hybrid_rerank" and not args.allow_degraded:
                raise RuntimeError(f"{method}: {hits.diagnostics.get('retrieval_diagnostics')}")
            lessons=experience.retrieve(args.bank,q) if args.bank else []
            ms=(time.perf_counter()-start)*1000
            assert len(set(h["product_id"] for h in hits))==len(hits)
            for h in hits:
                record=db.execute("SELECT pid,spec,cents FROM variants WHERE sku=?",(h["sku"],)).fetchone()
                assert record==(h["product_id"],h["spec"],h["reference_cents"])
            rank=next((j for j,h in enumerate(hits,1) if h["product_id"]==target),0)
            sku_rank=rank if rank and hits[rank-1]["spec"] in expected else 0
            rows.append(dict(index=i, method=method, rank=rank,sku_rank=sku_rank, recalled_lessons=len(lessons),
                             over_budget=sum(cap is not None and h['reference_cents']>cap*100 for h in hits),
                             skus=[h['sku'] for h in hits],ms=round(ms,2)))
            if len(rows)==1 or len(rows)%10==0:
                print(len(rows),summary(rows),flush=True)
    result=dict(summary=summary(rows),results=rows)
    print(result["summary"])
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("archive",type=Path)
    p.add_argument("--catalog",type=Path,default=shopsim.DEFAULT)
    p.add_argument("--bank",type=Path,help="可选，仅统计经验检索条数，不改变商品排序")
    p.add_argument("--allow-degraded",action="store_true",help="允许向量或精排不可用，仅用于降级诊断")
    p.add_argument("--output",type=Path,default=Path("evals/runs/shopsim.json"))
    run(p.parse_args())
