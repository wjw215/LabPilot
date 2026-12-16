import json
from contextlib import closing

import pytest
from fastapi import HTTPException

from labpilot.local import context
from labpilot.local.runtime import Runtime
from labpilot.local.history import SearchCases, ranked
from labpilot.local.store import Store


@pytest.fixture
def store(tmp_path,monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    with closing(Store(tmp_path,interactive=False)) as db:
        yield db


def purchase(db,sku="MX3",name="罗技 无线鼠标",day="2026-01-06",value=179):
    rt=Runtime(db,0)
    rt.state.update(reported_purchase={"title":name,"sku":sku,"reference_cents":29900},
                    agent="报销",category="设备耗材",status="待补充或核对")
    body=f"支付成功\n商户订单号: ORD-{sku}\n实付金额: {value}\n{day}"
    rt.state["docs"]=[db.attach_bytes("支付.txt",body.encode())]
    rt.checkpoint()
    return rt


def call(name,**args):
    return {"role":"assistant","content":None,"tool_calls":[dict(id=name,type="function",
            function=dict(name=name,arguments=json.dumps(args)))]}


def script(*steps):
    steps=iter(steps)
    def invoke(msgs,tools):
        step=next(steps)
        if callable(step):
            step=step(msgs,tools)
        return (step if isinstance(step,dict) else {"content":step}),{"prompt_tokens":24,"completion_tokens":9}
    return invoke


def test_context_editing_archive_and_scope(store,monkeypatch):
    monkeypatch.setattr(context,"TOOL_TRIGGER",1)
    def finish(messages,tools):
        results=[json.loads(m["content"]) for m in messages if m["role"]=="tool"]
        assert results[0]["archived"]
        assert "archived" not in results[-1] and "archived" not in results[-2]
        return "完成"
    rt=Runtime(store,model=script(call("products",query="鼠标"),call("policy",query="采购"),call("inspect"),finish))
    rt.turn("推荐并比较鼠标")
    ref=rt.state["recent_refs"][0]["ref"]
    assert "鼠标" in rt.invoke("recall",{"ref":ref})["page"]
    other=Runtime(store,0)
    other.state["agent"]="采购"
    with pytest.raises(HTTPException):
        other.invoke("recall",{"ref":ref})


def test_pages_and_stale_archive(store):
    rt=Runtime(store,model=script(call("policy",query="鼠标"),"已查询"))
    rt.turn("鼠标采购制度")
    raw={"source":"example","items":[dict(title="很长的说明"*400,sku="ABC",spec="",reference_cents=100)]}
    view=context.archive(rt,"products",raw)
    assert len(view["excerpt"])==context.PAGE
    rest=context.recall(rt,view["ref"],view["next_offset"])
    assert json.loads(view["excerpt"]+rest["page"])==raw
    policy=context.archive(rt,"policy",rt.cards[-1][1])
    rt.policy_day="2000-01-01"
    with pytest.raises(HTTPException):
        context.recall(rt,policy["ref"],0)


def test_summary_replaces_only_early_turns(store,monkeypatch):
    monkeypatch.setattr(context,"SUMMARY_TRIGGER",30)
    rt=purchase(store)
    rt.state["history"]=[dict(role=role,content="之前的需求有所改变"*15)
                         for _ in range(6) for role in ("user","assistant")]
    def summarize(messages,tools):
        assert not tools and "ORD-MX3" not in str(messages)
        return "用户偏好低噪声，正在补票。"
    def answer(messages,tools):
        facts=json.loads(messages[-1]["content"])["context"]
        assert "偏好低噪声" in facts["summary"]
        assert facts["reported_purchase"]["sku"]=="MX3"
        assert facts["documents"][0]["cents"]==17900
        return "请补发票"
    rt.model=script(summarize,answer)
    rt.turn("继续")
    assert len(rt.state["history"])==8 and rt.state["summary"]
    assert any(e.get("summarized")==6 for e in rt.events)
    assert Runtime(store,rt.id).state["summary"]==rt.state["summary"]


def test_untrusted_summary_rolls_back(store,monkeypatch):
    monkeypatch.setattr(context,"SUMMARY_TRIGGER",20)
    rt=purchase(store)
    old=[dict(role=r,content="长期旧对话"*5) for _ in range(6) for r in ("user","assistant")]
    rt.state.update(history=list(old),summary="保留原摘要")
    rt.model=script("实付9999元","请核对")
    rt.turn("继续")
    assert rt.state["summary"]=="保留原摘要" and rt.state["history"][:-2]==old
    assert any("summary_rejected" in e for e in rt.events)


@pytest.mark.parametrize(("text","query"),[("那只罗技的票总算寄来啦","罗技"),("MX3 的电子票出了","MX3")])
def test_interpret_then_restore(store,text,query):
    old=purchase(store)
    def after(messages,tools):
        ctx=json.loads(messages[-1]["content"])["context"]
        assert ctx["resumed"] and ctx["documents"][0]["cents"]==17900
        return call("verify")
    rt=Runtime(store,0,model=script(call("handoff",target="报销"),
                                  call("search_cases",query=query,missing_document="发票",intent="resume"),
                                  call("resume_case",case_id=old.id),after,"请提交发票"))
    rt.turn(text)
    assert rt.id==old.id and rt.state["agent"]=="报销"
    assert any(e.get("resumed")==old.id for e in rt.events)


def test_amount_dates_and_ambiguity(store):
    old=purchase(store)
    purchase(store,"AB1",day="2026-05-01",value=200)
    def search(**kw):
        return ranked(store.db,0,SearchCases(intent="resume",**kw),"罗技那单补票")
    assert search(query="罗技")["total"]==2
    assert search(query="罗技",paid_cents=17900)["items"][0]["id"]==old.id
    assert not search(paid_cents=17900)["can_resume"]
    assert not search(paid_cents=29900)["items"]
    assert search(query="罗技",end_date="2026-03-01")["total"]==1
    assert search(order_ref="ORD-MX3")["items"][0]["id"]==old.id
    assert not search(query="不存在")["items"]


def test_attachments_require_confirmation_before_binding(store):
    old=purchase(store)
    rt=Runtime(store,0,model=script(call("search_cases",query="罗技",intent="resume")))
    rt.turn("罗技那单的票",rawfiles=[("发票.txt","发票金额:179".encode())])
    assert rt.id!=old.id and rt.cards[0][0]=="history"
    assert store.db.execute("select count(*) from evidence").fetchone()[0]==1
    assert not rt.state["docs"]


def test_disk_index_backfills_legacy_cases(store):
    old=purchase(store)
    with store.db:
        store.db.execute("DROP TABLE case_index")
    with closing(Store(store.root,interactive=False)) as db:
        result=ranked(db.db,0,SearchCases(sku="MX3",intent="resume"),"把MX3找回来")
        assert result["items"][0]["id"]==old.id


def test_history_choice_survives_restart_and_checks_revision(store):
    one=purchase(store)
    two=purchase(store,"MX4",day="2026-02-24")
    rt=Runtime(store,0,model=script(call("search_cases",query="罗技",intent="resume")))
    rt.turn("那只罗技的票好了")
    assert len(rt.state["history_choices"])==2
    second=rt.state["history_choices"][1]["id"]
    again=Runtime(store,rt.id,model=script("完成"))
    again.turn("第二笔")
    assert again.id==second
    rt=Runtime(store,0,model=script(call("search_cases",query="罗技",intent="resume")))
    rt.turn("罗技的票")
    first=rt.state["history_choices"][0]["id"]
    assert first in (one.id,two.id)
    Runtime(store,first,model=script("完成")).turn("核对凭证")
    with pytest.raises(HTTPException,match="旧事项已变化"):
        Runtime(store,rt.id,model=script()).turn("第一笔")


def test_model_cannot_force_resume_with_guessed_filters(store):
    purchase(store)
    for args in (dict(query="MX3"), dict(query="罗技", sku="MX3"),
                 dict(query="罗技", paid_cents=17900), dict(order_ref="ORD-MX3")):
        query = SearchCases(intent="resume", **args)
        assert not ranked(store.db, 0, query, "给之前罗技MX30的那笔补票")["can_resume"]
