"""Evaluation contracts, without model credentials or external data."""
from copy import deepcopy
import json

import pytest

from evals import agent, metrics, run, suites
from local_model_stub import call, scripted


def test_ranked_metrics_and_duplicate_ids():
    gold=["A","B"]
    got=["C","A","A","B"]
    assert metrics.recall_at_k(got,gold,2)==.5
    assert metrics.precision_at_k(got,gold,3)==pytest.approx(2/3)
    assert metrics.mrr(got,gold)==.5
    assert metrics.ndcg_at_k(list(reversed(gold)),gold,2)<1
    assert suites.scores(["C","D","A"],gold,2)["mrr"]==0


def test_fixtures_do_not_mix_unavailable_and_empty_cases(monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    cases=list(suites.product_cases())
    assert len({r["id"] for r,_ in cases})==len(cases)
    assert sum(r["id"].startswith("gx-") for r,_ in cases)==67
    assert all(r["gold"] or r.get("skip") or r["group"]=="lab-budget" for r,_ in cases)
    rows=run.execute(["product"],False,{"lab-04","lab-05"})
    agg=run.summarize(rows,"BM25")["groups"]["product"]
    # 旧题按人民币原币种标注。Globex 将其他币种折为人民币，因此需如实报告冲突。
    assert agg["positive"]==1 and agg["empty_ok"]==[0,1] and agg["recall"]==1
    negative=next(r for r in rows if r["id"]=="lab-04")
    assert negative["critical"]==["应为空却返回候选"]
    assert not any(r.get("skip") for r,_ in cases)


def test_evidence_and_dates(monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    rows=run.execute(["policy"],False,set())
    result=run.summarize(rows,"BM25")
    assert result["groups"]["policy"]["date_ok"]==[6,6]
    assert result["groups"]["policy"]["positive"]==24
    assert result["counts"]["OBSERVE"]==4
    assert not result["blocks"]


def test_full_receipt_suite_checks_real_exports_and_zero_false_accepts(tmp_path):
    rows=run.execute(["receipt"],False,set())
    report=run.summarize(rows,"BM25")
    g=report["groups"]["receipt"]
    assert g["passed"]==g["count"]==33
    assert g["false_accept"]==g["false_reject"]==0
    assert run.write(report,tmp_path/"evidence")==0
    assert not (tmp_path/"evidence"/"badcases.jsonl").read_text()
    assert all("docs" not in row for row in rows)


def test_detects_wrong_total_and_mismatched_baseline(tmp_path):
    c=suites.inputs("receipts")[0]
    changed=dict(c,paid_cents=1)
    outcome=suites.receipt(changed)
    assert "核算金额错误" in outcome["critical"]
    rows=run.execute(["receipt"],False,{c["id"]})
    report=run.summarize(rows,"BM25")
    base=deepcopy(report)
    report["groups"]["receipt"]["pass_rate"]=.7
    run.compare(report,base,.02)
    assert report["blocks"] and run.write(report,tmp_path/"blocked")==1
    with pytest.raises(ValueError):
        run.compare(report,dict(base,data_hash="other"),.02)


def test_failure_report_keeps_id_but_not_secrets(tmp_path,monkeypatch):
    def broken(r):
        raise RuntimeError("do-not-log-secret")
    monkeypatch.setattr(suites,"receipt",broken)
    report=run.summarize(run.execute(["receipt"],False,{"one-cent"}),"BM25")
    assert run.write(report,tmp_path/"fail")==1
    bad=(tmp_path/"fail"/"badcases.jsonl").read_text()
    assert json.loads(bad)["id"]=="one-cent" and "do-not-log-secret" not in bad


def test_structured_agent_scoring_ignores_model_claims(monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    row=suites.inputs("agent")[0]
    wrong=agent.run(row,scripted("已为你查到符合预算的耳机"))
    assert wrong["problems"]
    ok=agent.run(row,scripted(call("products",query="耳机",max_yuan=500),"已检索"))
    assert not ok["problems"] and not ok["critical"]
    assert ok["model_calls"]==2 and ok["trace"][0]["agent"]=="采购"
    assert "商品超预算" in agent.run(row,scripted(call("products",query="耳机"),"完成"))["critical"]


def test_switch_preserves_source_facts(monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    sku=suites.catalog_search(suites.CATALOG,"蓝牙耳机")[1]["sku"]
    outcome=agent.run(suites.inputs("agent")[2],scripted(
        call("switch_case",case_id=1),call("select",sku=sku),"选好了"))
    assert not outcome["problems"] and not outcome["critical"]
