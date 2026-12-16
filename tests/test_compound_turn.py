"""Integration tests of role boundaries, saved assessments and tool scheduling."""
import json
from contextlib import closing
from threading import Barrier

import pytest
from fastapi import HTTPException

from labpilot.local import reads, runtime
from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from labpilot.local.tools import schemas
from local_model_stub import batch, call, scripted
from test_context_memory import purchase


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE", raising=False)
    with closing(Store(tmp_path,interactive=False)) as store:
        yield store


def summary(rt, case_id):
    rt.state.update(agent="采购",pending="请查鼠标的缺件")
    rt.invoke("search_cases", {"query":"鼠标"})
    return rt.invoke("get_case_summary", {"case_id":case_id})


def test_snapshot_survives_restart_and_unrelated_turns(db,monkeypatch):
    old=purchase(db)
    rev=old.rev
    old.state["summary"]="新摘要"
    old.checkpoint()
    def forbid(*args):
        pytest.fail("a summary lookup must not reverify the old case")
    monkeypatch.setattr(Runtime,"report",forbid)
    with closing(Store(db.root)) as store:
        data=summary(Runtime(store,0),old.id)
        assert data["valid"] and data["evidence_revision"]==rev
        assert data["paid_cents"]==17900 and len(data["missing_documents"])==2
        assert store.load(old.id)[1]==rev+1


def test_policy_change_and_old_cases_never_forge_success(db,tmp_path):
    rules=tmp_path/"policies"
    rules.mkdir()
    file=rules/"rule.md"
    file.write_text("设备采购")
    old=purchase(db)
    old.policy_dir=rules
    old.execute("verify",{})
    rt=Runtime(db,0,policy_dir=rules)
    assert summary(rt,old.id)["valid"]
    file.write_text("新版设备采购")
    invalid=summary(rt,old.id)
    assert not invalid["valid"] and invalid["paid_cents"] is None and "重新核验" in invalid["issues"][0]
    old.execute("verify",{})
    assert summary(rt,old.id)["valid"]
    with db.db:
        db.db.execute("DELETE FROM case_assessments")
    assert not summary(rt,old.id)["valid"]


def test_receipt_correction_duplicate_and_removal(db):
    old=purchase(db)
    invoice=db.attach_bytes("发票.txt","发票号码: INV777\n金额: 179".encode())
    old.state["docs"].append(invoice)
    old.checkpoint()
    rt=Runtime(db,0)
    assert "发票" in summary(rt,old.id)["kinds"]
    other=Runtime(db,0)
    other.state.update(agent="报销",docs=[db.attach_bytes("发票.txt","发票号码: INV777\n金额: 90".encode())])
    other.checkpoint()
    assert not summary(rt,old.id)["valid"]
    old.execute("verify",{})
    assert any("其他事项" in issue for issue in summary(rt,old.id)["issues"])
    other.detach(other.state["docs"][0])
    assert not summary(rt,old.id)["valid"]
    old.detach(invoice)
    assert "缺少发票凭证" in summary(rt,old.id)["issues"]
    with db.db:
        db.db.execute("UPDATE evidence SET parsed=json_set(parsed,'$.cents',42) WHERE id=?",
                      (old.state["docs"][0],))
    assert not summary(rt,old.id)["valid"]
    old.execute("verify",{})
    assert summary(rt,old.id)["paid_cents"]==42


def test_role_allowlists_apply_to_direct_calls(db):
    rt=Runtime(db,0)
    for role, forbidden in [("采购",{"verify","package","mail","files","resume_case"}),
                            ("报销",{"products","select","record_purchase"})]:
        rt.state["agent"]=role
        names={item["function"]["name"] for item in schemas(role)}
        assert {"policy","get_case_summary","search_cases"} <= names
        assert not names & forbidden
        for tool in forbidden:
            with pytest.raises(HTTPException) as caught:
                rt.invoke(tool,{})
            assert caught.value.status_code==403
    assert not schemas("未知")


def test_three_independent_reads_overlap_and_merge_in_order(db,monkeypatch):
    old=purchase(db)
    gate=Barrier(3,timeout=4)
    def wrapped(fn):
        def run(*args):
            gate.wait()
            return fn(*args)
        return run
    for module, name in [(reads,"search_snapshot"),(runtime,"catalog_search"),(runtime,"retrieve")]:
        monkeypatch.setattr(module,name,wrapped(getattr(module,name)))
    def inspect(messages,tools):
        assert [m["tool_call_id"] for m in messages[-3:]]==["tool-0","tool-1","tool-2"]
        return call("get_case_summary",case_id=old.id)
    rt=Runtime(db,0,model=scripted(batch(call("search_cases",query="鼠标",latest=True),
        call("policy",query="耗材"),call("products",query="耳机",max_yuan=500)),inspect,"已汇总"))
    active=rt.id
    assert rt.turn("找500元以内耳机，查耗材规定和上次鼠标还缺什么")=="已汇总"
    assert [k for k,_ in rt.cards]==["policy","products","case_report"]
    assert rt.cards[-1][1]["paid_cents"]==17900 and rt.id==active
    assert rt.inspect()["candidates"] and all(p["reference_cents"]<=50000 for p in rt.inspect()["candidates"])
    assert not any(e.get("switched") for e in rt.events)


def test_ambiguity_does_not_drop_other_query_or_switch(db):
    purchase(db)
    purchase(db,"M220")
    rt=Runtime(db,0,model=scripted(batch(call("search_cases",query="鼠标"),
                                          call("products",query="耳机",max_yuan=500))))
    active=rt.id
    answer=rt.turn("找耳机并看鼠标报销")
    assert "款候选" in answer and "2 笔" in answer
    assert [k for k,_ in rt.cards]==["products","history"]
    display=rt.state["display"]
    rt.turn("第二笔")
    assert rt.id==active and rt.state["display"]==display and rt.cards[0][0]=="case_report"


def test_bad_sibling_preserves_good_result(db, tmp_path):
    old=purchase(db)
    def check(messages,tools):
        assert "error" in json.loads(messages[-2]["content"])
        assert json.loads(messages[-1]["content"])["can_inspect"]
        return call("get_case_summary",case_id=old.id)
    rt=Runtime(db,0,catalog=tmp_path/"missing",model=scripted(batch(
        call("products",query="耳机"),call("search_cases",query="鼠标")),check,"商品库无法读取"))
    rt.turn("查鼠标缺件，顺便看下耳机")
    assert rt.cards[-1][0]=="case_report"
    assert [e["ok"] for e in rt.events if e.get("tool")]==[False,True,True]


def test_handoff_rebuilds_target_context_and_blocks_second_transfer(db):
    def after(messages,tools):
        ctx=json.loads(messages[-1]["content"])["context"]
        transfer=ctx["handoff_context"]
        assert transfer["completed"]==["products"] and transfer["remaining_goal"]=="核对本单"
        assert transfer["case_id"] is ctx["case_id"] is None and "display_id" not in transfer
        assert not any(m["role"]=="tool" for m in messages)
        assert "handoff" not in {t["function"]["name"] for t in tools}
        return call("verify")
    rt=Runtime(db,0,model=scripted(call("products",query="耳机"),
        call("handoff",target="报销",remaining_goal="核对本单"),after,"完成"))
    rt.turn("查耳机，然后核对本单")
    assert "handoff_context" not in db.load(rt.id)[2]
    assert [k for k,_ in rt.cards]==["products","verify"]


def test_continuation_after_combined_read_keeps_budget_but_not_old_amount(db):
    mouse=purchase(db)
    rt=Runtime(db,0,model=scripted(batch(call("products",query="耳机",max_yuan=500),
        call("search_cases",query="鼠标")),call("get_case_summary",case_id=mouse.id),"已完成"))
    rt.turn("找500元内耳机并查鼠标进度")
    again=Runtime(db,rt.id)
    ctx=json.loads(again.messages("还是选第一款")[-1]["content"])["context"]
    assert ctx["product_search"]["max_yuan"]==500
    assert "17900" not in json.dumps(ctx) and "documents" not in ctx


def test_deepseek_stream_parallel_call_ids(db,monkeypatch):
    import httpx
    from labpilot.local.model import DeepSeek

    monkeypatch.setenv("DEEPSEEK_API_KEY","test")
    old=purchase(db)
    responses=iter([
        batch(call("products",query="耳机",max_yuan=500),call("search_cases",query="鼠标")),
        call("get_case_summary",case_id=old.id),
        {"content":"完成"},
    ])
    requests=[]
    def handler(request):
        body=json.loads(request.content)
        requests.append(body)
        item=next(responses)
        calls=item.get("tool_calls")
        if calls:
            for i,c in enumerate(calls):
                c["index"]=i
        chunk={"id":"stream","model":"m","object":"chat.completion.chunk","created":1,
               "choices":[{"index":0,"delta":item,"finish_reason":"tool_calls" if calls else "stop"}]}
        return httpx.Response(200,headers={"content-type":"text/event-stream"},
                              text="data: "+json.dumps(chunk)+"\n\ndata: [DONE]\n\n")
    rt=Runtime(db,0,model=DeepSeek(transport=httpx.MockTransport(handler)))
    assert rt.turn("500元以内耳机，鼠标还差什么？")=="完成"
    assert len(requests)==3
    assert "products" in {tool["function"]["name"] for tool in requests[0]["tools"]}
    assert [m["tool_call_id"] for m in requests[1]["messages"][-2:]]==["tool-0","tool-1"]
    assert json.loads(requests[2]["messages"][-1]["content"])["valid"]
