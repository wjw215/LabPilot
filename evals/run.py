"""Run: python -m evals.run [--hybrid] [--suite product|policy|receipt|agent]."""
import argparse
import hashlib
import json
import math
import os
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import agent, metrics, suites, judge
from .suites import DATA, ROOT, CATALOG, DEMO

DEFAULT=("product","policy","receipt")
NAMES={"product":"商品检索","policy":"制度检索","receipt":"报销核验","agent":"真实 Agent"}
RANKING=("recall","precision","mrr","ndcg")


def dumps(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,allow_nan=False)


def fingerprint(paths):
    h=hashlib.sha256()
    for p in sorted(paths,key=lambda p:(p.name, p.parent.name if p!=CATALOG else "")):
        h.update(p.name.encode())
        h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def percentile(values,p):
    return sorted(values)[max(0,math.ceil(len(values)*p)-1)] if values else None


def cases(names,hybrid):
    if "product" in names:
        for row,offers in suites.product_cases():
            yield "product",row,lambda r: suites.product(r,offers,hybrid)
    if "policy" in names:
        for row in suites.policy_cases():
            yield "policy",row,lambda r: suites.policy(r,hybrid)
    if "receipt" in names:
        for row in suites.inputs("receipts"):
            yield "receipt",dict(row,group=row["category"]),suites.receipt
    if "agent" in names:
        for row in suites.inputs("agent"):
            yield "agent",row,agent.run


def execute(names,hybrid,only,*,use_judge=False):
    if only:
        available={r["id"] for _,r,_ in cases(names,hybrid)}
        if only-available:
            raise ValueError("用例编号与所选套件不匹配")
    rows=[]
    for suite,row,run in cases(names,hybrid):
        if only and row["id"] not in only:
            continue
        record={"suite":suite,**{k:v for k,v in row.items() if k not in ("docs","other")}}
        if not row.get("skip"):
            start=time.perf_counter()
            try:
                record.update(run(row,use_judge=True) if suite=="agent" and use_judge else run(row))
            except Exception as exc:
                record.update(error=type(exc).__name__,status=getattr(exc,"status_code",None))
            record["ms"]=round((time.perf_counter()-start)*1000,2)
        rows.append(record)
        if suite=="agent":
            print(row["id"],record.get("error") or record.get("judge",{}).get("error") or record.get("problems") or record.get("critical") or "OK",flush=True)
    ids={r["id"] for r in rows}
    if not rows or len(ids)!=len(rows) or only-ids:
        raise ValueError("用例 ID 不存在、重复或所选套件为空")
    return rows


def verdict(r):
    if r.get("skip"):
        return "SKIP"
    if r.get("error"):
        return "ERROR"
    if r.get("critical"):
        return "P0"
    if r.get("judge",{}).get("error"):
        return "ERROR"
    if r.get("problems"):
        return "P1"
    return "OBSERVE" if "unsupported_hits" in r else "PASS"


def aggregate(rows):
    counted=[r for r in rows if r["verdict"]!="SKIP"]
    valid=[r for r in counted if not r.get("error")]
    result=dict(count=len(counted),skipped=len(rows)-len(counted),errors=sum(r["verdict"]=="ERROR" for r in counted),
                p95_ms=percentile([r["ms"] for r in counted],.95))
    queried=[r for r in valid if "recall" in r]
    if queried:
        k=suites.LIMIT if rows[0]["suite"]=="product" else 3
        results=[metrics.QueryResult(r["query"],r["found"],r.get("gold",[r.get("target")]),
                                    **{n:r[n] for n in RANKING}) for r in queried]
        agg=metrics.evaluate(results,k)
        result.update(k=k,positive=len(queried),**{key:getattr(agg,key) for key in RANKING})
    for name,condition in [("unsupported_hits",lambda r:"unsupported_hits" in r),
                           ("empty_ok",lambda r:r.get("gold")==[]),
                           ("date_ok",lambda r:r["group"]=="validity")]:
        selected=[r for r in valid if condition(r)]
        if selected:
            result[name]=[sum(r.get("unsupported_hits",r["verdict"]=="PASS") for r in selected),len(selected)]
    if rows[0]["suite"] in ("receipt","agent"):
        result["passed"]=sum(r["verdict"]=="PASS" for r in counted)
        result["pass_rate"]=round(result["passed"]/len(counted),4) if counted else None
    if rows[0]["suite"]=="receipt":
        result.update(false_accept=sum(bool(r["issues"]) and r["exported"] for r in valid),
                      false_reject=sum(not r["issues"] and not r["exported"] for r in valid),
                      amount_correct=sum(r["calculated"]==r["paid_cents"] for r in valid))
    if rows[0]["suite"]=="agent":
        attempts=[r["judge"] for r in valid if "judge" in r]
        if attempts:
            rated=[j for j in attempts if not j.get("error")]
            result["judge"]=dict(version=judge.VERSION, count=len(rated),errors=len(attempts)-len(rated),
                                 flagged=sum(j["review"] for j in rated),
                                 calls=sum(j["calls"] for j in attempts),
                                 **{m:round(sum(j[m] for j in rated)/len(rated),4) if rated else None
                                    for m in judge.DIMENSIONS})
            for key in ("input_tokens","output_tokens"):
                result["judge"][key]=sum(j[key] for j in attempts) if all(j[key] is not None for j in attempts) else None
        result.update(tool_rejections=sum(len(r["rejected"]) for r in valid),
                      parallel_cases=sum(r["parallel"] for r in valid))
        for key in ("model_calls","input_tokens","output_tokens","handoffs"):
            values=[r.get(key) for r in counted]
            result[key]=sum(values) if values and None not in values else None
    return result


def summarize(rows,mode):
    for r in rows:
        r["verdict"]=verdict(r)
    groups={}
    for name in NAMES:
        part=[r for r in rows if r["suite"]==name]
        if not part:
            continue
        groups[name]=aggregate(part)
        for group in sorted({r["group"] for r in part}):
            groups[name+"/"+group]=aggregate([r for r in part if r["group"]==group])
    sources=list((ROOT.parent/"labpilot").rglob("*.py"))+list(ROOT.glob("*.py"))
    fixtures=[*(p for p in DATA.glob("*.jsonl") if p.name!="judge_checks.jsonl"),ROOT/"queries.tsv",CATALOG,*DEMO.glob("*.md*")]
    blocks=[r["id"] for r in rows if r["verdict"] in ("ERROR","P0")]
    if all(r["verdict"] in ("SKIP","OBSERVE") for r in rows):
        blocks.append("无可评分样本")
    return dict(created=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
                mode=mode,model=(os.environ.get("LAB_LOCAL_MODEL") or "deepseek-flash") if "agent" in groups else None,
                data_hash=fingerprint(fixtures),code_hash=fingerprint(sources),python=sys.version.split()[0],
                groups=groups,blocks=blocks,counts=dict(Counter(r["verdict"] for r in rows)),cases=rows)


def compare(report,baseline,tolerance):
    def ids(r):
        return {(c["id"],bool(c.get("skip"))) for c in r["cases"]}
    if report["data_hash"]!=baseline["data_hash"] or ids(report)!=ids(baseline):
        raise ValueError("数据指纹或用例选集不同，无法比较")
    def judging(rep):
        return {(j["version"],j.get("model")) for r in rep["cases"] if (j:=r.get("judge"))}
    if judging(report)!=judging(baseline):
        raise ValueError("裁判版本、模型或评测方式不同")
    delta={}
    for key,values in report["groups"].items():
        before=baseline["groups"][key]
        if before.get("k")!=values.get("k"):
            raise ValueError("检索截断位置不同，无法比较")
        for metric in (*RANKING,"pass_rate"):
            if metric not in before or before[metric] is None:
                continue
            label=f"{key}.{metric}"
            if values.get(metric) is None:
                report["blocks"].append(label+" 缺失")
                continue
            change=round(values[metric]-before[metric],4)
            delta[label]=change
            if change < -tolerance:
                report["blocks"].append(f"{label} {change:+.4f}")
    report.update(delta=delta,baseline=baseline["created"],tolerance=tolerance)


def explain(r):
    j=r.get("judge",{})
    if j.get("error"):
        return "、".join(r.get("critical",[])+r.get("problems",[])+["裁判异常 "+j["error"]])
    return "、".join(r.get("critical",[])+r.get("problems",[])) or r.get("error") or r.get("skip","")


def markdown(report):
    lines=["# LabPilot 评测报告","",f"{report['created']} · {report['mode']} · {report['gate']}",
           "", " · ".join(f"{n} {v}" for n,v in report["counts"].items()),"",
           "| 套件与分组 | 执行 | 跳过 | P95 毫秒 | 结果 |","|---|---:|---:|---:|---|"]
    for key,g in report["groups"].items():
        name,_,group=key.partition("/")
        details=[]
        if g.get("positive"):
            details.append(f"正例 {g['positive']}，K={g['k']}")
            details.extend(f"{m.upper()} {g[m]:.4f}" for m in RANKING)
        if "passed" in g:
            details.append(f"通过 {g['passed']}/{g['count']}")
        for metric,label in [("date_ok","时效正确"),("empty_ok","正确返回空"),("unsupported_hits","无依据题返回候选")]:
            if metric in g:
                n,d=g[metric]
                details.append(f"{label} {n}/{d}")
        if "false_accept" in g:
            details.append(f"误放 {g['false_accept']}，误拦 {g['false_reject']}，金额正确 {g['amount_correct']}")
        if "model_calls" in g:
            details.append(f"调用 {g['model_calls']}，输入/输出 token {g['input_tokens']}/{g['output_tokens']}，移交 {g['handoffs']}")
        if (j:=g.get("judge")):
            details.append(f"裁判有效 {j['count']}，异常 {j['errors']}，需复核 {j['flagged']}，忠实/覆盖/澄清（满分 2）{j['groundedness']}/{j['completeness']}/{j['clarification']}，裁判输入/输出 token {j['input_tokens']}/{j['output_tokens']}")
        label=NAMES[name]+(" · "+group if group else "")
        lines.append(f"| {label} | {g['count']} | {g['skipped']} | {g['p95_ms']} | {'，'.join(details)} |")
    lines+=["","检索分数按正例宏平均，按实际展示顺序计算。无依据题仅观察是否召回候选。报销样本为合成文本，Agent 规则核验动作和状态。"]
    if any("judge" in r for r in report["cases"]):
        lines+=["","独立模型调用只评合成对话。单项低于 2 分标记复核，规则错误不被评分覆盖。耗时包含裁判。逐条理由与证据见 results.json。"]
    if report["blocks"]:
        lines+=["","## 阻断项","",*["- "+x for x in report["blocks"]]]
    if "delta" in report:
        lines+=["","## 相对基线的变化","",*[f"- {k} {v:+.4f}" for k,v in report["delta"].items() if v]]
    lines+=["","## 需复查与跳过的样本",""]
    for r in report["cases"]:
        if explain(r):
            lines.append(f"- {r['id']} · {r['verdict']} · {r.get('query',r['group'])} · {explain(r)}")
    if not any(explain(r) for r in report["cases"]):
        lines.append("本次没有需复查或跳过的样本。")
    return "\n".join(lines)+"\n"


def write(report,out,strict=False):
    if strict:
        report["blocks"].extend(r["id"] for r in report["cases"] if r["verdict"]=="P1")
    report["gate"]="BLOCK" if report["blocks"] else "REVIEW" if report["counts"].get("P1") else "PASS"
    out.mkdir(parents=True,exist_ok=False)
    (out/"results.json").write_text(dumps(report)+"\n",encoding="utf8")
    bad=[r for r in report["cases"] if r["verdict"] in ("P0","P1","ERROR")]
    (out/"badcases.jsonl").write_text("".join(dumps(r)+"\n" for r in bad),encoding="utf8")
    (out/"report.md").write_text(markdown(report),encoding="utf8")
    print(report["gate"],report["counts"],out/"report.md")
    return int(bool(report["blocks"]))


def main():
    p=argparse.ArgumentParser(description="LabPilot 评测。仅显式选择 agent 才调用 DeepSeek。")
    p.add_argument("--suite",choices=(*DEFAULT,"agent"),action="append")
    p.add_argument("--only",action="append",default=[],help="用例编号，可重复")
    p.add_argument("--out",type=Path,help="新建报告目录")
    p.add_argument("--hybrid",action="store_true")
    p.add_argument("--judge",action="store_true",help="用单独的 DeepSeek 请求评估 Agent 回答，仅限合成对话")
    p.add_argument("--trace-dir",type=Path,help="保存不含正文的 Langfuse OTLP 请求体")
    p.add_argument("--strict",action="store_true",help="P1 失败也返回非零退出码")
    p.add_argument("--baseline",type=Path)
    p.add_argument("--max-drop",type=float,default=.02)
    args=p.parse_args()
    if (args.judge or args.trace_dir) and "agent" not in (args.suite or []):
        p.error("--judge 和 --trace-dir 要求显式指定 --suite agent")
    if args.trace_dir:
        os.environ["LAB_TRACE_DIR"]=str(args.trace_dir)
    if not 0<=args.max_drop<=1:
        p.error("--max-drop 需在 0 和 1 之间")
    if args.hybrid:
        os.environ["HYBRID_RECALL_ENABLED"]="1"
        cache=Path(os.getenv("LAB_MODEL_CACHE") or ROOT.parents[1]/"globex/.cache/retrieval-models")
        if not cache.is_dir():
            p.error("请设置 LAB_MODEL_CACHE")
        os.environ["LAB_MODEL_CACHE"]=str(cache)
    hybrid=os.getenv("HYBRID_RECALL_ENABLED","0") in ("1","true","True")
    with_models=bool(os.getenv("LAB_MODEL_CACHE"))
    mode=("hybrid" if with_models else "BM25") if hybrid else ("embedding_rerank" if with_models else "keyword_2gram")
    out=args.out or ROOT/"runs"/datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    if args.trace_dir and args.trace_dir.resolve().is_relative_to(out.resolve()):
        p.error("--trace-dir 请使用报告目录以外的路径")
    if out.exists():
        p.error("输出目录已存在，避免覆盖历史结果")
    try:
        rows=execute(args.suite or DEFAULT,hybrid and with_models,set(args.only),use_judge=args.judge)
        report=summarize(rows,mode)
        if args.baseline:
            compare(report,json.loads(args.baseline.read_text(encoding="utf8")),args.max_drop)
    except ValueError as exc:
        p.error(str(exc))
    return write(report,out,args.strict)


if __name__=="__main__":
    sys.exit(main())
