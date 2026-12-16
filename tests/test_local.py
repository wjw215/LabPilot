from local_model_stub import call, scripted, purchase_selected
import json
from zipfile import ZipFile

import httpx
import pytest
from fastapi import HTTPException

from labpilot.local.__main__ import export
from labpilot.local.runtime import Runtime
from labpilot.local.store import Store


@pytest.fixture()
def store(tmp_path,monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    db = Store(tmp_path/"local",interactive=False)
    yield db
    db.close()


@pytest.fixture()
def catalog(tmp_path):
    items = []
    for i in range(3):
        sku = dict(currency="CNY",sku_id=f"M{i}",spec="黑",price_major=100+i,stock=10)
        items.append(json.dumps(dict(title="无线鼠标"+(" 静音" if i==1 else ""),
                                     canonical_product_id=str(i),skus=[sku])))
    path = tmp_path/"catalog.jsonl"
    path.write_text("\n".join(items))
    return path


def test_continuity(store,catalog):
    rt=Runtime(store,catalog=catalog,model=scripted(
        call("policy",query="鼠标"),"规定",call("products",query="无线鼠标"),"请选择",
        call("policy",query="鼠标"),"需要发票"))
    rt.turn("学校关于鼠标的报销规定")
    assert rt.state["policy"] and rt.state["agent"]=="采购"
    rt.turn("按规定找几款无线鼠标")
    assert not any(e.get("switched") for e in rt.events)
    second=rt.inspect()["candidates"][1]
    rt.turn("第二款能报销吗？")
    assert rt.state["agent"]=="采购" and not any(e.get("switched") for e in rt.events)
    assert rt.state["selected"] is None
    assert not rt.state["docs"]
    rt=Runtime(store,catalog=catalog,model=scripted(
        purchase_selected,call("handoff",target="报销"),call("verify"),"请补件",call("handoff",target="采购"),call("products",query="静音鼠标",top_k=1),"请选择",
        call("products",query="显示器"),"无结果"))
    rt.turn("我买了第二款，帮我报销")
    assert any(e.get("switched") for e in rt.events) and rt.state["agent"]=="报销"
    assert rt.state["selected"]==second
    assert rt.state["status"]=="待补充或核对"
    rt.turn("重新推荐静音鼠标")
    assert [x["sku"] for x in rt.inspect()["candidates"]]==["M1"]
    with pytest.raises(HTTPException):
        rt.turn("第二款怎么样")
    rt.turn("帮我选显示器")
    assert not rt.inspect()["candidates"]


def test_handoff_and_usage(store,catalog):
    model=scripted(call("handoff",target="报销"),call("policy",query="设备"),"请核对制度")
    rt=Runtime(store,model=model,catalog=catalog)
    assert rt.turn("请查一下")=="请核对制度"
    assert rt.state["agent"]=="报销"
    assert sum(e.get("input",0) for e in rt.events)==66
    assert [e["tool"] for e in rt.events if "tool" in e]==["handoff","policy"]
    assert rt.state["policy"]


def test_specialist_handoff_and_resume(store, monkeypatch):
    from labpilot.local import orchestration

    runs = []
    get_agent = orchestration.agent

    def observe(role):
        graph = get_agent(role)
        runs.append(graph)
        return graph

    def check_reimbursement(messages, tools):
        assert "你负责核验" in messages[0]["content"]
        names = {t["function"]["name"] for t in tools}
        assert "verify" in names and "record_purchase" not in names
        return "请补发票"

    monkeypatch.setattr(orchestration, "agent", observe)
    rt = Runtime(store, model=scripted(call("handoff", target="报销"), check_reimbursement))
    rt.turn("帮我核验报销材料")
    resumed = Runtime(store, rt.id, model=scripted(check_reimbursement))
    resumed.turn("还缺什么？")
    first, second, followup = runs
    assert first is not second and followup is second


def test_loop_guards(store):
    transfer=call("handoff",target="报销")
    rt=Runtime(store,model=scripted(transfer,call("handoff",target="采购")))
    with pytest.raises(HTTPException) as exc:
        rt.turn("帮忙")
    assert "反复" in exc.value.detail
    rt.model=scripted(call("inspect"),call("inspect"))
    with pytest.raises(HTTPException) as exc:
        rt.turn("继续")
    assert "重复" in exc.value.detail


def test_unknown_permissions_and_validation(store):
    rt=Runtime(store,model=scripted(call("products",query="鼠标"),call("policy",query=2),
                                   call("read_path",path="/secret"),"停止"))
    rt.state["agent"]="报销"
    rt.turn("报销")
    assert [e["ok"] for e in rt.events if "tool" in e]==[False,False,False]


def test_timeout_and_stale_writer(store):
    def timeout(*a):
        raise httpx.ReadTimeout("unreachable")
    rt=Runtime(store,model=timeout)
    second=Runtime(store,model=scripted("继续"))
    with pytest.raises(HTTPException):
        rt.turn("查制度")
    assert Runtime(store).state["pending"]=="查制度"
    with pytest.raises(HTTPException) as exc:
        second.turn("覆盖")
    assert exc.value.status_code==409


def test_export_and_privacy(store,tmp_path):
    paths=[]
    for kind in ["发票","订单","支付"]:
        path=tmp_path/(kind+".txt")
        path.write_text(kind+"\n订单号: secret-order\n金额: 101.00\n商户: secret-merchant\n发票号码: DEMO")
        paths.append(path)
    rt=Runtime(store,model=scripted("待补","已补"))
    rt.turn("我已买",paths[:2])
    with pytest.raises(HTTPException):
        export(rt)
    rt.turn("补交",paths)
    assert len(rt.state["docs"])==3
    assert rt.state["status"]=="可导出"
    with ZipFile(export(rt)) as z:
        assert len(z.namelist())==5 and not z.testzip()
        assert json.loads(z.read("清单.json"))["cents"]==10100
    assert "secret-" not in json.dumps(rt.messages("检查"))
    other=Runtime(store,0,model=scripted(call("new_case"),"完成"))
    with pytest.raises(HTTPException):
        other.turn("报销",paths)
    with store.db:
        store.db.execute("UPDATE evidence SET raw=?",(b"changed",))
    with pytest.raises(HTTPException):
        export(rt)


def test_symlink_not_followed(store,tmp_path):
    p=tmp_path/"fake.txt"
    p.symlink_to(store.root/"local.sqlite3")
    with pytest.raises(HTTPException):
        Runtime(store,model=scripted()).turn("凭证",[p])


def test_changed_policy_clears_stale_context(store,tmp_path):
    folder=tmp_path/"policies"
    folder.mkdir()
    policy=folder/"制度.md"
    policy.write_text("设备采购旧规定 1000元")
    rt=Runtime(store,model=scripted(call("policy",query="设备采购"),"旧规定"),policy_dir=folder)
    rt.turn("制度")
    assert "旧规定" in json.dumps(rt.messages("继续"),ensure_ascii=False)
    policy.write_text("设备采购新规定")
    assert "旧规定" not in json.dumps(rt.messages("继续"),ensure_ascii=False)


def test_model_selects_tools_and_can_recover(store,catalog):
    rt=Runtime(store,model=scripted(call("products",query="无线 鼠标"),"请选择。"),catalog=catalog)
    rt.turn("推荐鼠标")
    second=rt.inspect()["candidates"][1]
    again=Runtime(store,model=scripted(purchase_selected,call("handoff",target="报销"),call("verify"),"请提供订单。"),catalog=catalog)
    again.turn("买了第二款，帮我报销")
    assert again.state["reported_purchase"]==second
    assert again.state["status"]=="待补充或核对"
    assert "candidates" not in again.messages("继续")[-1]["content"]


def test_detach_then_reassign(store,tmp_path):
    p=tmp_path/"订单.txt"
    p.write_text("订单号: lp-3")
    rt=Runtime(store,model=scripted("完成"))
    rt.turn("报销",[p])
    key=rt.state["docs"][0]
    rt.detach(key)
    assert not Runtime(store,rt.id).state["docs"]
    other=Runtime(store,0,model=scripted("完成"))
    other.turn("报销",[p])
    assert other.state["docs"]==[key] and p.exists()
