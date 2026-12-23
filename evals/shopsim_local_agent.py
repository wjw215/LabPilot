"""Local structured generation of procurement products arguments, without network egress."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time

import httpx
from labpilot.local import tools
from labpilot.local.orchestration import PROMPTS
from .shopsim_agent import load

MODEL = "qwen2.5:1.5b"
SYSTEM = PROMPTS["采购"] + "本轮只生成 products 工具参数。先输出 bm25_query（3到10个关键词，用空格分隔，不要输出标点或解释），然后输出 query 原句。"


def generate(client, query):
    schema={"type":"object","properties":{
        "bm25_query":{"type":"string","minLength":1,"maxLength":100},
        "query":{"type":"string","enum":[query]}},
        "required":["bm25_query","query"],"additionalProperties":False}
    response=client.post("/v1/chat/completions",json=dict(model=MODEL,stream=False,
        response_format={"type":"json_schema","json_schema":{"name":"products","schema":schema}},
        messages=[dict(role="system",content=SYSTEM),dict(role="user",content=query)],
        temperature=0,max_tokens=512))
    response.raise_for_status()
    reply=response.json()
    args=tools.Products.model_validate_json(reply["choices"][0]["message"]["content"])
    if args.query!=query or not (args.bm25_query or "").strip():
        raise ValueError("incomplete products call")
    return args,reply["usage"]["total_tokens"]


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("archive",type=Path)
    parser.add_argument("--split",type=Path,default=Path("evals/runs/shopsim-dual/split.json"))
    parser.add_argument("--out",type=Path,default=Path("evals/runs/shopsim-qwen"))
    args=parser.parse_args()
    gold,groups=load(args.archive,args.split)
    folder=args.out/"queries"
    folder.mkdir(parents=True,exist_ok=True)
    with httpx.Client(base_url="http://127.0.0.1:19456",trust_env=False,timeout=150) as client:
        def job(pair):
            n,i=pair
            path=folder/f"{i}.json"
            if path.exists():
                return
            q=gold[i]["instructions"][0]["instruction"].strip()
            start=time.perf_counter()
            params,tokens=generate(client,q)
            data=dict(index=i,model=MODEL,args=params.model_dump(exclude_none=True),copied=True,
                      tokens=tokens,generation_ms=round((time.perf_counter()-start)*1000))
            tmp=path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data,ensure_ascii=False))
            tmp.replace(path)
            if n<=2 or n%10==0:
                print(n,data["generation_ms"],flush=True)

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(job, enumerate(groups["dev"],1)))

if __name__=="__main__":
    main()
