"""Offline evaluation. Run from project root with python -m evals.benchmark."""
import argparse
import json
import os
from pathlib import Path
from statistics import mean

from labpilot.domain import search

ROOT = Path(__file__).resolve().parents[1]


def evaluate(hybrid=False):
    if hybrid and not os.getenv("LAB_MODEL_CACHE"):
        raise RuntimeError("请指定 LAB_MODEL_CACHE")
    if not hybrid:
        os.environ.pop("LAB_MODEL_CACHE", None)
    rows = [dict(title=p.name, text=p.read_text(encoding="utf8"), version=1)
            for p in sorted((ROOT / "examples/policies").glob("*.md"))]
    cases = []
    for line in Path(__file__).with_name("queries.tsv").read_text(encoding="utf8").splitlines():
        target, query, phrase = line.split("\t")
        hits = search(rows, query, 3)
        if hybrid and any("rerank" not in h for h in hits):
            raise RuntimeError("混合检索已回退，请检查模型和依赖")
        gold = [r for r in rows if r["title"].startswith(target + "-") and phrase in r["text"]]
        if target != "-" and len(gold) != 1:
            raise ValueError(line)
        rank = next((i for i, h in enumerate(hits, 1)
                     if gold and h["source"] == gold[0]["title"] and phrase in h["text"]), 0)
        cases.append(dict(query=query, expected=target, evidence=phrase, rank=rank,
                          sources=[h["source"] for h in hits]))
    pos = [c["rank"] for c in cases if c["expected"] != "-"]
    neg = [c for c in cases if c["expected"] == "-"]
    return dict(mode="hybrid" if hybrid else "BM25", positive=len(pos), negative=len(neg),
                hit1=mean(r == 1 for r in pos), hit3=mean(r > 0 for r in pos),
                mrr3=mean(1/r if r else 0 for r in pos),
                unsupported_with_hits=sum(bool(c["sources"]) for c in neg), cases=cases)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--hybrid", action="store_true")
    result = evaluate(parser.parse_args().hybrid)
    print(json.dumps(result, ensure_ascii=False, indent=2))
