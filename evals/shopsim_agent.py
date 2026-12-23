"""Use the procurement assistant's products call on the fixed Fine development split."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import time

from labpilot.local import shopsim, tools
from labpilot.local.model import DeepSeek
from labpilot.local.orchestration import system_prompt

PROMPT = system_prompt("采购") + """
本轮仅执行采购商品搜索，用户给出一条独立需求。直接调用一次 products，提供 query 和 bm25_query，
不要追问或回答。仅设置这两个字段和明确的 max_yuan，top_k 为 5。"""
SCHEMA = [x for x in tools.schemas("采购") if x["function"]["name"] == "products"]


def generate(i, q, folder):
    path = folder / f"{i}.json"
    model = DeepSeek()
    key = hashlib.sha256(json.dumps([model.model, PROMPT, SCHEMA, q], sort_keys=True).encode()).hexdigest()
    if path.exists():
        saved = json.loads(path.read_text())
        if saved["key"] == key:
            return saved
    messages = [{"role":"system","content":PROMPT}, {"role":"user","content":q}]
    start = time.perf_counter()
    tokens = 0
    for attempt in range(3):
        try:
            msg, usage = model(messages, SCHEMA)
            tokens += usage.get("total_tokens", 0)
            call, = msg.get("tool_calls", [])
            fn = call["function"]
            if fn["name"] != "products":
                raise ValueError("invalid tool")
            args = tools.Products.model_validate_json(fn["arguments"])
            if not (args.bm25_query or "").strip():
                raise ValueError("missing keywords")
            data = dict(index=i, key=key, model=model.model, args=args.model_dump(exclude_none=True),
                        copied=args.query.strip()==q, tokens=tokens, attempts=attempt+1,
                        generation_ms=round((time.perf_counter()-start)*1000))
            tmp=path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data,ensure_ascii=False))
            tmp.replace(path)
            return data
        except Exception as exc:
            if attempt==2 or getattr(exc,"status_code",None) in (401,402,403):
                raise RuntimeError(f"query {i}: {type(exc).__name__} {getattr(exc,'status_code','')}") from exc
            time.sleep(2**attempt)


def load(archive, split):
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=shopsim.DIGEST:
        raise ValueError("Fine version mismatch")
    with gzip.open(archive) as stream:
        gold=[x for x in json.load(stream) if x["tag"]=="eval"]
    groups=json.loads(split.read_text())
    ids=groups["dev"]
    if len(set(ids))!=200 or len(ids)!=200 or set(ids)&set(groups["test"]):
        raise ValueError("Invalid development split")
    return gold,groups


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("archive",type=Path)
    parser.add_argument("--split",type=Path,default=Path("evals/runs/shopsim-dual/split.json"))
    parser.add_argument("--out",type=Path,default=Path("evals/runs/shopsim-agent"))
    parser.add_argument("--generate",action="store_true",help="Call DeepSeek for missing development queries")
    args=parser.parse_args()
    gold,groups=load(args.archive,args.split)
    folder=args.out/"queries"
    folder.mkdir(parents=True,exist_ok=True)
    if args.generate:
        def job(i):
            return generate(i,gold[i]["instructions"][0]["instruction"].strip(),folder)
        with ThreadPoolExecutor(max_workers=5) as pool:
            for n,item in enumerate(pool.map(job,groups["dev"]),1):
                if n==1 or n%20==0:
                    print(n,item["index"],flush=True)


if __name__=="__main__":
    main()
