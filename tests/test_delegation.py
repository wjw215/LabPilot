"""Exercise real routing, SQLite sessions and sticky routing with scripted model calls."""
import json
import pytest
from fastapi import HTTPException
from contextlib import closing


from labpilot.local import context
from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from local_model_stub import call, scripted
from test_local_web import client, send


def test_private_memories_survive_handoff_and_restart(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,0,model=scripted("选静音轴"))
        rt.turn("只要安静的键盘")
        rt.state["summary"]="采购私有摘要"
        rt.state["last_lookup"]={"title":"键盘历史"}
        ref=context.archive(rt,"products",dict(items=[]))["ref"]
        rt.state["recent_refs"]=[dict(tool="products",ref=ref)]
        rt.state["reported_purchase"]=dict(sku="K1",title="键盘",reference_cents=40000)
        rt.checkpoint()
        sid=rt.session_id

        def billing(messages,tools):
            data=json.loads(messages[-1]["content"])["context"]
            assert not messages[1:-1] and not data["summary"] and not data["recent_refs"]
            assert not data["last_lookup"] and "candidates" not in data
            assert data["reported_purchase"]["sku"]=="K1"
            assert data["handoff_context"]["remaining_goal"]=="核对本单"
            return "请补充发票"
        rt.model=scripted(call("handoff",target="报销",remaining_goal="核对本单"),billing)
        rt.turn("现在报销")
        with pytest.raises(HTTPException):
            rt.invoke("recall",{"ref":ref})
        rt.state["summary"]="报销私有摘要"
        rt.checkpoint()
    with closing(Store(tmp_path,interactive=False)) as db:
        def shopping(messages,tools):
            data=json.loads(messages[-1]["content"])["context"]
            assert [m["content"] for m in messages[1:-1]]==["只要安静的键盘","选静音轴"]
            assert data["summary"]=="采购私有摘要" and data["recent_refs"][0]["ref"]==ref
            assert "请补充发票" not in str(messages) and "报销私有摘要" not in str(messages)
            return "继续选购"
        rt=Runtime(db,session_id=sid,model=scripted(call("handoff",target="采购"),shopping))
        rt.turn("回到选购")
        rt=Runtime(db,session_id=sid,model=scripted(call("handoff",target="报销"),"继续报销"))
        rt.turn("继续报销")
        assert rt.state["summary"]=="报销私有摘要"
        assert "请补充发票" in str(rt.state["history"]) and "静音轴" not in str(rt.state["history"])


def test_no_implicit_child_and_no_delegation_capability(tmp_path):
    from labpilot.local.tools import allowed_tools
    for role in ("采购","报销"):
        assert "delegate_task" not in allowed_tools(role)
    with client(tmp_path,model_factory=lambda *_:scripted(call("delegate_task",target="采购",goal="买鼠标"),"请另开对话")) as c:
        state=send(c,c.post("/api/new").json(),"另外买鼠标")["value"]
        assert len(state["history"])==1 and not state["workbench"]["active"]
        assert any(t.get("tool")=="delegate_task" and not t["ok"] for t in state["trace"])
