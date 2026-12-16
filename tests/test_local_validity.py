from local_model_stub import call, scripted
from contextlib import closing
import json
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from labpilot.local.tools import policies
from labpilot.local.web import build
from labpilot.local.validity import query_day


@pytest.fixture
def rules(tmp_path, monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    folder=tmp_path/"rules"
    folder.mkdir()
    (folder/"a.md").write_text("制度编号：R\n生效日期：2025年1月1日\n鼠标旧规定")
    (folder/"b.md").write_text("鼠标新规定")
    (folder/"b.md.json").write_text(json.dumps(dict(policy_id="R",valid_from="2026-01-01",valid_to="2026-06-30")))
    return folder


def test_dates(rules):
    def names(day):
        return [hit["source"] for hit in policies(rules,"鼠标",day)]
    assert names("2024-12-31")==[]
    assert names("2025-01-01")==names("2025-12-31")==["a.md"]
    assert names("2026-01-01")==names("2026-06-30")==["b.md"]
    assert names("2026-07-01")==[]
    (rules/"c.md").write_text("鼠标采购")
    assert policies(rules,"鼠标","2026-07-01")[0]["validity"]=="时效待核实"
    (rules/"b.md.json").write_text('{"valid_from":"2026-02-29"}')
    with pytest.raises(HTTPException):
        names("2026-07-01")
    with pytest.raises(HTTPException):
        query_day("2025-10-11购买，2026-02-03报销")


def test_cache_and_history(tmp_path,rules):
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,policy_dir=rules,model=scripted(*([call("policy",query="鼠标"),"已查询"]*3)))
        rt.turn("2025年3月8日 鼠标规定")
        assert rt.state["policy"][0]["source"]=="a.md"
        rt.turn("那发票呢")
        assert rt.state["policy_as_of"]=="2025-03-08"
        rt.turn("2026-03-08呢")
        assert rt.state["policy"][0]["source"]=="b.md"
        rt.state["history"]=[{"role":"assistant","content":"旧结论"}]
        (rules/"b.md.json").write_text('{"policy_id":"R","valid_from":"2026-06-01"}')
        assert "旧结论" not in json.dumps(rt.messages("继续"),ensure_ascii=False)
        assert rt.state["policy"]==[]


def test_web_defaults_to_model(tmp_path,rules):
    history=[]
    def factory(emit,check):
        def run(messages,tools):
            history.append(messages[-1])
            if len(history)==1:
                return {"tool_calls":[{"id":"1","function":{"name":"policy","arguments":'{"query":"鼠标"}'}}]},{}
            return {"content":"模拟回答"},{}
        return run
    app=build(tmp_path,model_factory=factory,policies=rules)
    with TestClient(app,base_url="http://127.0.0.1:8212",headers={"X-LabPilot":app.state.token}) as c:
        s=c.get("/api/state").json()
        r=c.post("/api/run",data=dict(task=s["id"],rev=s["rev"],run="default",text="查2025-04-06鼠标报销规定"))
        assert json.loads(r.text.splitlines()[-1])["kind"]=="done"
        assert len(history)==2
        assert json.loads(history[-1]["content"])["hits"][0]["source"]=="a.md"
