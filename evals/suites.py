"""调用个人版真实的检索、凭证解析、账本和导出接口。测试数据均为合成数据。"""
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fastapi import HTTPException

from labpilot.domain import digest
from labpilot.local import ledger
from labpilot.local.package import export
from labpilot.local.runtime import Runtime, DEMO
from labpilot.local.store import Store
from labpilot.local.products import LIMIT
from labpilot.local.tools import CATALOG, catalog_search
from labpilot.local.validity import retrieve
from . import metrics

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "fixtures"


def inputs(name):
    return [json.loads(line) for line in (DATA / (name+".jsonl")).read_text(encoding="utf8").splitlines() if line.strip()]


def scores(found, gold, k):
    return dict(recall=metrics.recall_at_k(found,gold,k), precision=metrics.precision_at_k(found,gold,k),
                mrr=metrics.mrr(found[:k],gold), ndcg=metrics.ndcg_at_k(found,gold,k))


def product_cases():
    from labpilot.globex.exchange_rate import ExchangeRateTable
    from labpilot.globex.records import _product_from_record
    rates=ExchangeRateTable()
    products,offers={},{}
    for line in CATALOG.read_text(encoding="utf8").splitlines():
        item=_product_from_record(json.loads(line))
        key=item.canonical_product_id or item.product_id
        products[item.product_id]=key
        for sku in item.skus:
            if sku.stock>0:
                offers[sku.sku_id]=(key,rates.convert(sku.price,"CNY").amount_in_minor_units)
    for i,row in enumerate(inputs("globex"),1):
        yield dict(id=f"gx-{i:02}",group="globex-"+row["kind"],query=row["query"],
                   budget=row.get("price_max_major"),ship_to=row.get("ship_to"),
                   excluded_material_tags=row.get("excluded_material_tags",[]),
                   required_material_tags=row.get("required_material_tags",[]),
                   gold=list(dict.fromkeys(products[p] for p in row["relevant"]))),offers
    for row in inputs("lab"):
        yield dict(id=row["id"],group="lab-budget",query=row["query"],
                   budget=row["price_max_major"],gold=row["relevant"]),offers


def product(row,offers,hybrid):
    hits=catalog_search(CATALOG,row["query"],row["budget"],ship_to=row.get("ship_to"),
                        excluded_material_tags=row.get("excluded_material_tags",()),
                        required_material_tags=row.get("required_material_tags",()))
    found=[h["product"] for h in hits]
    failures=[]
    diagnostics=hits.diagnostics
    if diagnostics.get("retrieval_variant") and len(set(found))!=len(found):
        failures.append("同型号重复推荐")
    for h in hits:
        if offers.get(h["sku"])!=(h["product"],h["reference_cents"]):
            failures.append("库存、币种、价格或型号与目录不符")
        if row["budget"] is not None and h["reference_cents"]>row["budget"]*100:
            failures.append("超预算")
    if hybrid and diagnostics.get("recall_strategy") not in ("hybrid_rerank","exact_id_lookup"):
        failures.append("混合检索回退")
    gold=row["gold"]
    if not gold and found:
        failures.append("应为空却返回候选")
    return dict(found=found,retrieval=diagnostics,methods=sorted({h["method"] for h in hits}),critical=failures,
                **(scores(found,gold,LIMIT) if gold else {}),
                problems=(["未完整召回标注型号"] if set(gold)-set(found) else []))


def policy_cases():
    for i,line in enumerate((ROOT/"queries.tsv").read_text(encoding="utf8").splitlines(),1):
        target,query,phrase=line.split("\t")
        yield dict(id=f"policy-{i:02}",query=query,group="unsupported" if target=="-" else "policy",
                   target=target,phrase=phrase,day="2026-01-15")
    for row in inputs("policy_extra"):
        yield dict(row,group="paraphrase",day="2026-01-15")
    for day,expected in [("2024-12-31",None),("2025-01-01","旧版"),("2025-12-31","旧版"),
                         ("2026-01-01","新版"),("2026-06-30","新版"),("2026-07-01",None)]:
        yield dict(id="date-"+day,query="采购比价要求",day=day,group="validity",target=expected)


def temporal(row):
    with TemporaryDirectory() as td:
        folder=Path(td).resolve()
        for title,start,end in [("旧版","2025-01-01",None),("新版","2026-01-01","2026-06-30")]:
            p=folder/(title+".md")
            p.write_text("虚构制度 "+title+" 采购比价要求。",encoding="utf8")
            p.with_suffix(".md.json").write_text(json.dumps(
                dict(policy_id="采购",valid_from=start,valid_to=end)),encoding="utf8")
        hits=retrieve(folder,row["query"],row["day"])[0]["hits"]
        found=[Path(h["source"]).stem for h in hits]
        gold=[row["target"]] if row["target"] else []
        return dict(found=found,critical=[] if found==gold else ["制度版本不适用"])


def policy(row,hybrid):
    if row["group"]=="validity":
        return temporal(row)
    hits=retrieve(DEMO,row["query"],row["day"])[0]["hits"]
    sources=[h["source"] for h in hits]
    result=dict(found=sources,methods=sorted({h["method"] for h in hits}),critical=[])
    if hybrid:
        from labpilot.local.school import profile
        expected=profile()["method"]
        if any(h["method"]!=expected for h in hits):
            result["critical"].append("制度检索策略回退")
    if row["target"]=="-":
        return dict(result,unsupported_hits=bool(hits))
    docs=[p for p in DEMO.glob(row["target"]+"-*.md") if row["phrase"] in p.read_text(encoding="utf8")]
    if len(docs)!=1:
        raise ValueError("制度金标失效")
    expected=docs[0].name
    # 只有正确来源、可核对页码和原文证据同时命中才计分。
    ranked=[h["source"] if h["page"]==1 and row["phrase"] in h["text"] else "missing-"+str(i)
            for i,h in enumerate(hits)]
    score=scores(ranked,[expected],3)
    return dict(result,**score,problems=[] if score["recall"] else ["未召回原文证据"])


def receipt(row):
    with TemporaryDirectory() as td, closing(Store(Path(td),interactive=False)) as store:
        if row.get("other"):
            other=Runtime(store,0)
            other.state.update(docs=[store.attach_bytes("原件.txt",row["other"].encode())],agent="报销")
            other.checkpoint()
        rt=Runtime(store,0)
        docs=[store.attach_bytes(f"材料{i}.txt",text.encode()) for i,text in enumerate(row["docs"])]
        rt.state.update(agent="报销",category=row["category"],docs=list(dict.fromkeys(docs)),
                        confirmed=[docs[i] for i in row.get("confirmed",[])])
        if "purchase" in row:
            rt.state["reported_purchase"]=dict(title="测试鼠标",sku="TEST",**row["purchase"])
        rt.checkpoint()
        report=rt.report()
        book=ledger.records(store.db,rt.id)["reimbursement"]
        failures,problems=[],[]
        actual=report["issues"]
        expected_ready=not row["issues"]
        expected_verified=row["paid_cents"] if expected_ready else None
        if report["paid_cents"]!=row["paid_cents"]:
            failures.append("核算金额错误")
        if book["verified_cents"]!=expected_verified or (book["status"]=="材料齐全")!=expected_ready:
            failures.append("账本核验状态或金额错误")
        if any(not any(code in msg for msg in actual) for code in row["issues"]):
            problems.append("未指出指定异常")
        if bool(actual)==expected_ready:
            failures.append("材料误放行" if actual==[] else "材料误拦截")
        try:
            path=export(rt)
        except HTTPException as exc:
            if exc.status_code!=422 or not actual or exc.detail!="；".join(actual):
                raise
            exported=False
        else:
            exported=True
            with ZipFile(path) as z:
                manifest=json.loads(z.read("清单.json"))
                expected={digest(t.encode()) for t in row["docs"]}
                blobs=[digest(z.read(n)) for n in z.namelist() if "/" in n]
                if (manifest["cents"]!=expected_verified or len(blobs)!=len(expected)
                        or set(blobs)!=expected or {d["sha"] for d in manifest["docs"]}!=expected
                        or "报销明细.xlsx" not in z.namelist() or z.testzip()):
                    failures.append("导出金额、凭证原件或文件清单不符")
        if exported!=expected_ready:
            failures.append("导出权限错误")
        return dict(critical=failures,problems=problems,calculated=report["paid_cents"],
                    verified=book["verified_cents"],detected=actual,exported=exported)
