"""Intent persists across searches but never grants access to every past SKU."""
from contextlib import closing
import json

import pytest
from fastapi import HTTPException

from labpilot.local import confirmations
from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from labpilot.local.tools import TOOLS, allowed_tools
from local_model_stub import call, scripted
from test_local_web import client, approve


def mouse(sku,price):
    return dict(sku=sku, title="同款无线鼠标", spec="黑色", reference_cents=price*100)


A,B,D,E=mouse("OLD-A",220),mouse("OLD-B",184),mouse("NEW-D",140),mouse("NEW-E",130)


@pytest.fixture
def shopping(tmp_path,monkeypatch):
    results=iter([[A,B],[D,E],[]])
    monkeypatch.setattr("labpilot.local.runtime.catalog_search",lambda *_:next(results))
    with closing(Store(tmp_path)) as db:
        rt=Runtime(db,0,model=scripted(
            call("products",query="无线鼠标",max_yuan=250),"请选择",
            call("select",position=2),"已选",
            call("products",query="无线鼠标",max_yuan=150),"新候选"))
        rt.turn("250元以内的无线鼠标")
        rt.turn("先选第二款")
        rt.turn("预算改成150元再找找")
        yield Runtime(db,session_id=rt.session_id)


def test_direct_comparison_and_reselection(shopping):
    rt=shopping
    assert "compare" not in TOOLS and "compare" not in allowed_tools("采购")
    def compare_directly(messages,tools):
        ctx=json.loads(messages[-1]["content"])["context"]
        assert ctx["selected"]==B
        assert [(p["position"],p["sku"]) for p in ctx["candidates"]]==[(1,"NEW-D"),(2,"NEW-E")]
        assert ctx["product_search"]["max_yuan"]==150
        return "OLD-B 184元，第一款140元。第一款比意向便宜44元。"
    rt.model=scripted(compare_directly,compare_directly,call("select",position=1),"已改选")
    display=rt.state["display"]
    for request in ("比较我选的第二款和现在这批的第一个","之前选中的和现在第一款各多少钱"):
        assert rt.turn(request)=="OLD-B 184元，第一款140元。第一款比意向便宜44元。"
        assert not rt.cards and not any(e.get("tool") for e in rt.events)
        assert rt.state["display"]==display and rt.state["selected"]==B
    rt.turn("改选第一款")
    assert rt.state["selected"]==D
    with pytest.raises(HTTPException):
        rt.purchase_item(B["sku"])
    assert not rt.store.db.execute("SELECT 1 FROM cases").fetchone()


def test_empty_search_preserves_only_intent_and_latest_budget(shopping):
    rt=shopping
    rt.model=scripted(call("products",query="无线鼠标",max_yuan=50),"没找到")
    rt.turn("换成50元以内")
    ctx=Runtime(rt.store,session_id=rt.session_id).projected()
    assert ctx["selected"]==B and ctx["candidates"]==[]
    assert ctx["product_search"]["max_yuan"]==50
    assert rt.purchase_item(B["sku"])==B
    with pytest.raises(HTTPException):
        rt.purchase_item(D["sku"])
    rt.state["pending"]="我买了第一款"
    with pytest.raises(HTTPException):
        rt.invoke("record_purchase",dict(sku=B["sku"],statement=rt.state["pending"]))
    rt.state["pending"]=""
    rt.focus(0)
    assert rt.state["selected"] is None
    with pytest.raises(HTTPException):
        rt.purchase_item(B["sku"])


def test_purchase_proposals_do_not_mutate_intent(shopping):
    rt=shopping
    for item,text in [(E,"我买的是NEW-E"),(D,"我买了第一款"),(B,"我买了之前选中的第二款")]:
        rt.model=scripted(call("record_purchase",sku=item["sku"],statement=text))
        rt.turn(text)
        card=confirmations.pending(rt)
        assert card["item"]==item and rt.state["selected"]==B
        confirmations.decide(rt,card["id"],"op-"+item["sku"],item==B)
        if item!=B:
            assert rt.state["selected"]==B and not rt.state.get("reported_purchase")
    assert rt.state["reported_purchase"]==B and rt.state["purchase_source"]["display"] is None


def test_purchase_rejects_unknown_or_mismatched_sku(shopping):
    rt=shopping
    rt.state["pending"]="我买了第一款"
    for item in (A,B,E):
        with pytest.raises(HTTPException):
            rt.invoke("record_purchase",dict(sku=item["sku"],statement=rt.state["pending"]))
    assert rt.proposal is None
    rt.state["pending"]="我买的是OLD-A"
    with pytest.raises(HTTPException):
        rt.invoke("record_purchase",dict(sku=A["sku"],statement=rt.state["pending"]))


@pytest.mark.parametrize("item",[B,D])
def test_web_purchase_checks_same_union(tmp_path,shopping,item):
    rt=shopping
    with client(tmp_path) as c:
        def propose(sku):
            return c.post(f"/api/purchase/{rt.id}?session_id={rt.session_id}",json=dict(sku=sku,rev=rt.rev))
        assert propose(A["sku"]).status_code==409
        result=propose(item["sku"]).json()
        assert result["confirmation"]["item"]==item and not result["purchase"]
        assert approve(c,result)["purchase"]["sku_id"]==item["sku"]


@pytest.mark.parametrize("wrong",["同款无线鼠标 OLD-B 18.4元","当前第一款14元","已选的第二款18.4元"])
def test_direct_comparison_price_guard_includes_intent_and_candidates(shopping,wrong):
    shopping.model=scripted(wrong)
    result=shopping.turn("比较原来的意向和现在的第一款")
    assert "核验未通过" in result and wrong not in result
    assert dict(shopping.cards)["selected"]==B and dict(shopping.cards)["products"]["items"]==[D,E]
