"""Run real ShopSimulator retrieval, including cross-encoder, on cached procurement calls."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
from unittest.mock import patch

from labpilot.globex import catalog_search as catalog
from labpilot.local import shopsim, tools
from .shopsim import FIXTURE, summary
from .shopsim_agent import load


def run(archive, split, folder, wait, raw=False):
    gold, groups = load(archive, split)
    caps = {i: cap for i, _, cap in json.loads(FIXTURE.read_text())}
    stages = {}
    fuse = catalog.reciprocal_rank_fusion
    rerank = catalog.CatalogSearchUseCase._rerank

    def observe(left, right, **kwargs):
        merged = fuse(left, right, **kwargs)
        if merged:
            stages.update(bm25=left, vector=right, pool=merged)
        return merged

    async def score(self, spec, scored):
        start = time.perf_counter()
        ordered = await rerank(self, spec, scored)
        stages.update(rerank=ordered, rerank_ms=round((time.perf_counter()-start)*1000, 2))
        return ordered

    def ranks(items):
        return [next((n for n, (_, p) in enumerate(items, 1) if p.canonical_product_id == target
                      and (not strict or p.description in expected)), 0) for strict in (False, True)]

    dest = folder/("raw" if raw else "full")
    dest.mkdir(parents=True, exist_ok=True)
    rows = []
    with closing(sqlite3.connect(shopsim.DEFAULT.resolve().as_uri()+"?mode=ro", uri=True)) as db, \
            patch.object(catalog, "reciprocal_rank_fusion", observe), \
            patch.object(catalog.CatalogSearchUseCase, "_rerank", score):
        for i in groups["dev"]:
            task = gold[i]["instructions"][0]
            q = task["instruction"].strip()
            target = "P"+gold[i]["asin"]
            expected = task["options"]
            data = {"model":"raw", "args":{"query":q}}
            if not raw:
                src = folder/"queries"/f"{i}.json"
                deadline = time.monotonic()+wait
                while not src.exists() and time.monotonic()<deadline:
                    time.sleep(1)
                data = json.loads(src.read_text())
                assert data["index"]==i and data["args"]["bm25_query"].strip()
            # Freeze the original demand and budget in both arms, including when the model paraphrases.
            args = tools.Products(query=q, bm25_query=data["args"].get("bm25_query"), max_yuan=caps.get(i))
            path = dest/f"{i}.json"
            if path.exists():
                row=json.loads(path.read_text())
                assert row["args"]==args.model_dump() and row["model"]==data["model"]
                rows.append(row)
                continue
            stages.clear()
            start = time.perf_counter()
            hits = tools.catalog_search(shopsim.DEFAULT, *args.search_args())
            ms = round((time.perf_counter()-start)*1000, 2)
            assert hits.diagnostics["recall_strategy"]=="hybrid_rerank" and "rerank" in stages
            assert len({h["product_id"] for h in hits})==len(hits)<=5
            for h in hits:
                assert db.execute("SELECT pid,spec,cents FROM variants WHERE sku=?",(h["sku"],)).fetchone()==(
                    h["product_id"],h["spec"],h["reference_cents"])
            rank = next((n for n,h in enumerate(hits,1) if h["product_id"]==target),0)
            sku_rank = rank if rank and hits[rank-1]["spec"] in expected else 0
            ordered = {}
            for pair in stages["rerank"]:
                ordered.setdefault(pair[1].canonical_product_id,pair)
            assert [p.product_id for _,p in list(ordered.values())[:5]]==[h["sku"] for h in hits]
            row = dict(index=i, args=args.model_dump(),model=data["model"],method=hits.diagnostics["recall_strategy"],
                       rank=rank,sku_rank=sku_rank,skus=[h["sku"] for h in hits],
                       over_budget=sum(caps.get(i) is not None and h["reference_cents"]>caps[i]*100 for h in hits),
                       ms=ms,rerank_ms=stages["rerank_ms"],count=len(stages["pool"]),
                       grouped=ranks(ordered.values()),**{k:ranks(stages[k]) for k in ("bm25","vector","pool","rerank")})
            path.write_text(json.dumps(row,ensure_ascii=False))
            rows.append(row)
            if len(rows)%10==0 or len(rows)==1:
                print(len(rows),ms,flush=True)
    valid = [r for r in rows if r["index"] not in groups["unavailable_specs"]]
    result = dict(summary=summary(rows), valid_specs=summary(valid), results=rows)
    (dest/"report.json").write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(result["summary"],result["valid_specs"])


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("archive",type=Path)
    parser.add_argument("--split",type=Path,default=Path("evals/runs/shopsim-dual/split.json"))
    parser.add_argument("--out",type=Path,default=Path("evals/runs/shopsim-qwen"))
    parser.add_argument("--wait",type=int,default=0)
    parser.add_argument("--raw",action="store_true")
    args=parser.parse_args()
    run(args.archive,args.split,args.out,args.wait,args.raw)
