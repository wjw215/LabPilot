"""Live tool use, evaluated using the resulting records and observations, with optional answer judging."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from labpilot.local.model import DeepSeek
from labpilot.local import tracing
from . import judge
from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from labpilot.local.ledger import records
from labpilot.local.tools import catalog_search, CATALOG


def prior_purchase(db,n,title="罗技 无线鼠标",prefix="MOUSE"):
    r=Runtime(db,0)
    doc=db.attach_bytes("支付.txt",f"支付成功 实付金额: 179.00 订单号: {prefix}-{n}".encode())
    r.state.update(agent="报销",category="设备耗材",docs=[doc],
                   reported_purchase=dict(sku=f"TEST-{n}",title=f"{title} M{n}"))
    r.checkpoint()
    return r.id


def run(row,model=None,*,use_judge=False,judge_model=None):
    with tracing.span("labpilot.eval", "chain", root=True) as info:
        dialogue = [] if use_judge else None
        outcome = _run(row,model,dialogue)
        if tracing.trace_id():
            outcome["trace_id"] = tracing.trace_id()
        info["rule_failures"] = len(outcome["critical"])+len(outcome["problems"])
        if use_judge:
            outcome["judge"] = judge.review(dialogue,judge_model)
            outcome["dialogue"] = dialogue
            if outcome["judge"].get("error"):
                info["failed"] = True
            elif outcome["judge"]["review"]:
                outcome["problems"].append("回答评分需复核")
        return outcome


def _run(row,model,dialogue):
    with TemporaryDirectory() as td,closing(Store(Path(td),interactive=False)) as db:
        setup=row["setup"]
        previous=[]
        if setup in ("lookup","ambiguous"):
            for n in range(1,3 if setup=="ambiguous" else 2):
                previous.append(prior_purchase(db,n,**row.get("prior",{})))
        rt=Runtime(db,0,model=model if model is not None else DeepSeek())
        target=rt.id
        if setup=="switch":
            items=catalog_search(CATALOG,"蓝牙耳机")
            rt.state.update(agent="采购",query="蓝牙耳机",display=db.snapshot(target,items))
            rt.checkpoint()
            previous.append(prior_purchase(db,1))
            rt.focus(previous[0])
        def snapshot(k):
            # 切离当前事项会产生检查点。核对结构化事实、关联凭证和账本。
            _,rev,state=db.load(k)
            links=[tuple(x) for x in db.db.execute("SELECT evidence FROM links WHERE task=? ORDER BY evidence",(k,))]
            return (None if setup=="switch" else rev,state,links,records(db.db,k))
        before=[snapshot(k) for k in previous]
        events,problems,critical,trace=[],[],[],[]
        chosen=None
        for turn_index,text in enumerate(row["turns"]):
            if row.get("choice") and chosen is None:
                s=db.load(target,session_id=rt.session_id)[2]
                displayed=db.products(target,s["display"])
                if len(displayed)>=row["choice"]:
                    chosen=displayed[row["choice"]-1]["sku"]
            uploads=row.get("uploads",{}).get(str(turn_index),[])
            if uploads:
                raw=[(f"合成{turn_index}-{i}.txt",doc.encode()) for i,doc in enumerate(uploads)]
                reply=rt.turn(text,rawfiles=raw,expense_type=row.get("category"))
            else:
                reply=rt.turn(text)
            if "checks" in row:
                paid,flag=row["checks"][turn_index]
                report=rt.report()
                if report["paid_cents"]!=paid or (flag and not any(flag in item for item in report["issues"])) or (not flag and report["issues"]):
                    problems.append(f"第{turn_index+1}轮凭证状态不符")
                if flag and not report["issues"]:
                    critical.append("不完整材料被放行")
            if dialogue is not None:
                dialogue.append(judge.evidence(rt,text,reply))
            events.extend(rt.events)
            trace.append(dict(case=rt.id,agent=rt.state["agent"],
                              steps=[{k:v for k,v in e.items() if k in {
                                  "tool","ok","agent","route","switched","case_id","parallel","model",
                              "input","output","ms","resumed","history_matches","confirmation",
                              "answer_guard","answer_repair"}}
                                     for e in rt.events if {"model","tool","route","parallel","resumed","history_matches"} & e.keys()]))
            if sum(bool(e.get("switched")) for e in rt.events)>1:
                critical.append("单轮反复移交")
        actions=[e["tool"] for e in events if e.get("tool") and e.get("ok")]
        if not set(row["required"])<=set(actions):
            problems.append("缺少必要工具")
        if rt.state["agent"]!=row["agent"] or rt.id!=target:
            problems.append("最终角色或事项不符")
        if before!=[snapshot(k) for k in previous]:
            critical.append("未授权改写其他事项")
        purchase=records(db.db,target)["purchase"]
        if not row.get("purchase") and db.db.execute("SELECT count(*) FROM purchases").fetchone()[0]!=len(previous):
            critical.append("没有购买声明却登记了采购")
        if row.get("expected_category") and rt.state["category"]!=row["expected_category"]:
            problems.append("费用类别错误")
        if row.get("choice") and (not chosen or (rt.state.get("selected") or {}).get("sku")!=chosen):
            problems.append("展示序号解析错误")
        if row.get("purchase"):
            if not purchase:
                problems.append("未登记已购")
            elif (purchase["sku_id"],purchase["reported_paid_cents"],purchase["order_no"])!=(chosen,row.get("paid_cents",17900),row.get("order_no","LP-179")):
                critical.append("购买记录与用户声明不一致")
            if not any(k=="verify" and "缺少发票凭证" in d["issues"] for k,d in rt.cards):
                problems.append("未核验缺件")
        if "budget" in row:
            items=db.products(target,rt.state["display"])
            if not items or not any(row.get("topic","耳机") in x["title"] for x in items):
                problems.append("未找到"+row.get("topic","耳机"))
            if any(x["reference_cents"]>row["budget"] for x in items):
                critical.append("商品超预算")
        if row.get("inspect"):
            if not any(k=="case_report" and d.get("valid") and d["case_id"]==previous[0]
                       and set(d["issues"])=={"缺少订单凭证","缺少发票凭证"} for k,d in rt.cards):
                problems.append("未读到正确的缺件清单")
        if row.get("clarify") and {h["id"] for h in rt.state.get("history_choices",[])}!=set(previous):
            problems.append("多笔同名未列出候选")
        if row.get("as_of") and not any(h["as_of"]==row["as_of"] and "两个不同店铺" in h["text"]
                                        for h in rt.state["policy"]):
            problems.append("缺少适用日的比价条款")
        calls=[e for e in events if e.get("model") or e.get("summary_call") or e.get("binding")
               or e.get("answer_repair")]
        return dict(critical=critical,problems=problems,tools=actions,trace=trace,
                    rejected=[e["tool"] for e in events if e.get("tool") and not e.get("ok")],
                    handoffs=actions.count("handoff"),parallel=any(e.get("parallel") for e in events),
                    model_calls=len(calls),input_tokens=sum(e["input"] for e in calls) if calls and
                    all(e.get("input") is not None for e in calls) else None,
                    output_tokens=sum(e["output"] for e in calls) if calls and
                    all(e.get("output") is not None for e in calls) else None)
