"""Exercise the real graph and SQLite. Only the model's tool decisions are scripted."""
import json
import threading
from contextlib import closing

import pytest
from fastapi import HTTPException

from labpilot.local.history import SearchCases, ranked
from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from local_model_stub import call, purchase_selected, scripted
from test_context_memory import purchase
from test_local_web import client


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    with closing(Store(tmp_path,interactive=False)) as store:
        yield store


def keyboard(db, model):
    rt = Runtime(db,0,model=model)
    rt.state.update(agent="采购",category="设备耗材",query="键盘",label="选键盘",
                    display=db.snapshot(rt.id,[dict(sku="K1",title="键盘",reference_cents=20000)]))
    rt.checkpoint()
    return rt


def test_inspect_latest_does_not_switch_or_write_to_other_case(db):
    latest = purchase(db,"M650","罗技 M650 无线鼠标","2026-03-01",179)
    purchase(db,"M220","罗技 M220 鼠标","2026-01-02",99)
    original = db.load(latest.id)
    def check(messages,tools):
        report=json.loads(messages[-1]["content"])
        assert report["paid_cents"]==17900 and report["read_only"]
        assert set(report["issues"])=={"缺少订单凭证","缺少发票凭证"}
        return "缺订单和发票"
    rt=keyboard(db,scripted(call("search_cases",query="罗技鼠标",latest=True),
                            call("get_case_summary",case_id=latest.id),check,
                            call("policy",query="键盘"),"可查政策"))
    start,display=rt.id,rt.state["display"]
    assert rt.turn("上次那个罗技鼠标的报销还差什么资料")=="缺订单和发票"
    assert rt.id==start and rt.state["agent"]=="采购" and rt.state["display"]==display
    assert rt.state["history"]==[] and db.load(latest.id)==original
    assert not any(e.get("switched") or e.get("classifier") for e in rt.events)
    assert "17900" not in json.dumps(rt.messages("继续"))
    rt.turn("那键盘能报销吗")
    assert rt.state["policy"] and rt.state["agent"]=="采购"
    assert not any(e.get("classifier") for e in rt.events)


def test_tied_or_unknown_dates_require_choice_without_switch(db):
    first = purchase(db,"M1")
    purchase(db,"M2")
    request=SearchCases(query="鼠标",latest=True)
    assert not ranked(db.db,0,request,"上次鼠标")["can_inspect"]
    first.state["docs"]=[]
    first.checkpoint()
    assert not ranked(db.db,0,request,"上次鼠标")["can_inspect"]
    rt=keyboard(db,scripted(call("search_cases",query="鼠标",latest=True)))
    active=rt.id
    rt.turn("上次鼠标缺什么")
    assert len(rt.state["history_choices"])==2
    rt=Runtime(db,active,model=scripted())
    rt.turn("第一笔")
    assert rt.id==active and rt.cards[0][0]=="case_report" and rt.state["agent"]=="采购"


def test_attachment_for_other_case_does_not_touch_active_purchase(db):
    mouse=purchase(db)
    rt=keyboard(db,scripted(call("search_cases",query="鼠标")))
    active=rt.id
    rt.turn("上次买的鼠标发票到了",rawfiles=[("发票.txt",b"invoice")])
    assert rt.id==active and not rt.state["docs"] and rt.state["agent"]=="采购"
    assert db.db.execute("SELECT count(*) FROM evidence").fetchone()[0]==1
    rt.model=scripted(call("verify"),"已检查")
    rt.turn("第一笔",rawfiles=[("发票.txt",b"invoice")])
    assert rt.id==mouse.id and len(rt.state["docs"])==2
    assert db.load(active)[2]["docs"]==[]


def test_default_entry_and_role_projection_after_handoff(db):
    entries=[]
    def after(messages,tools):
        assert "handoff" not in {t["function"]["name"] for t in tools}
        ctx=json.loads(messages[-1]["content"])["context"]
        assert ctx["purchase_source"]["source"]=="用户自述"
        assert ctx["reported_purchase"]["sku"]=="K1" and ctx["amount_evidence"]==[]
        assert "candidates" not in ctx
        return "尚无支付记录"
    base=scripted("先了解需求",purchase_selected,call("handoff",target="报销"),after)
    def model(messages,tools):
        entries.append({t["function"]["name"] for t in tools})
        return base(messages,tools)
    rt=Runtime(db,0,model=model)
    rt.turn("想选键盘")
    assert len(entries)==1 and "products" in entries[0] and "verify" not in entries[0]
    assert not any(e.get("classifier") for e in rt.events)
    rt.state["display"]=db.snapshot(rt.id,[dict(sku="K1",title="键盘",reference_cents=20000)])
    rt.turn("第一款已付款，请整理报销")
    assert len(entries)==4 and sum(bool(e.get("switched")) for e in rt.events)==1
    assert db.db.execute("SELECT paid FROM case_index WHERE task=?",(rt.id,)).fetchone()[0] is None


def test_no_arbitrary_target_or_fabricated_purchase(db):
    old=purchase(db)
    rt=keyboard(db,scripted("不登记"))
    rt.turn("假如买了第一款呢")
    assert not rt.state.get("reported_purchase")
    for name in ("get_case_summary","resume_case"):
        with pytest.raises(HTTPException):
            rt.invoke(name,{"case_id":old.id})
    with pytest.raises(HTTPException):
        rt.invoke("record_purchase",{"sku":"K1","statement":"已经买了"})
    assert "documents" not in rt.invoke("inspect",{})


def test_different_tabs_can_run_independent_cases(tmp_path):
    active=threading.Event()
    release=threading.Event()
    def factory(*_):
        def model(messages,tools):
            if json.loads(messages[-1]["content"])["request"]=="挑键盘":
                active.set()
                assert release.wait(6)
            return {"content":"完成"},{}
        return model
    with client(tmp_path,model_factory=factory) as c:
        a,b=[c.post("/api/new").json() for _ in range(2)]
        def run(case,uid,text):
            return c.post("/api/run",data=dict(task=case["id"],rev=case["rev"],run=uid,text=text))
        result=[]
        worker=threading.Thread(target=lambda:result.append(run(a,"one","挑键盘")))
        worker.start()
        try:
            assert active.wait(3)
            assert run(a,"duplicate","同一项").status_code==409
            other=run(b,"two","看鼠标")
            assert json.loads(other.text.splitlines()[-1])["value"]["id"]==b["id"]
        finally:
            release.set()
            worker.join(6)
        assert json.loads(result[0].text.splitlines()[-1])["value"]["id"]==a["id"]


def test_text_claim_handoff_sticks_and_does_not_grant_handoff_again(db):
    def first(messages,tools):
        assert "products" in {t["function"]["name"] for t in tools}
        return call("handoff", target="报销", remaining_goal="核验云服务器费用")
    def billing(messages,tools):
        names={t["function"]["name"] for t in tools}
        assert "verify" in names and names.isdisjoint({"products","handoff"})
        return "请提供账单"
    rt=Runtime(db,0,model=scripted(first,billing))
    rt.turn("帮我整理云服务器费用报销")
    assert [e["route"] for e in rt.events if "route" in e]==["采购","报销"]
    again=Runtime(db,rt.id,model=scripted("请提供消费账单"))
    again.turn("需要什么类型的账单？")
    assert [e["agent"] for e in again.events if e.get("model")]==["报销"]


def test_first_upload_bypasses_purchase(db):
    def first(messages,tools):
        names={t["function"]["name"] for t in tools}
        assert "verify" in names and "products" not in names
        return "收到材料"
    rt=Runtime(db,0,model=scripted(first))
    rt.turn("帮我核对",rawfiles=[("支付.txt","支付 金额: 10.00".encode())])
    assert [e["route"] for e in rt.events if "route" in e]==["报销"]


def test_handoff_can_reopen_purchase_without_a_second_role_switch(db):
    old=keyboard(db,scripted())
    old.state["reported_purchase"]=db.products(old.id,old.state["display"])[0]
    old.checkpoint()
    current=Runtime(db,0,model=scripted(
        call("handoff",target="报销"),
        call("search_cases",query="键盘",intent="resume"),
        call("resume_case",case_id=old.id),call("verify"),"请补材料"))
    first_id=current.id
    current.turn("键盘的发票到了，继续报销")
    assert current.id==old.id and current.state["agent"]=="报销"
    assert sum(bool(e.get("switched")) for e in current.events)==1
    assert not db.load(first_id)[2].get("handoff_context")
    assert current.cards[-1][0]=="verify"
