"""Chat-only navigation, attachment resolution and read-only progress."""
from contextlib import closing

import pytest

from labpilot.local.runtime import Runtime
from labpilot.local.sessions import workbench
from labpilot.local.store import Store
from local_model_stub import call, scripted
from test_context_memory import purchase


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE", raising=False)
    with closing(Store(tmp_path,interactive=False)) as store:
        yield store


def invoice(ref="", amount=179):
    body = f"发票\n订单号: {ref}\n金额: {amount}.00\n发票号码: TEST-90001"
    return [("发票.txt", body.encode())]


def test_order_match_restores_without_extra_model_call(db):
    mouse = purchase(db, "M650")
    rt = Runtime(db, 0, model=scripted(call("products",query="耳机"),"请挑选",
                                      call("verify"),"已核验"))
    rt.turn("选耳机")
    ear = rt.id
    rt.turn("核对凭证", rawfiles=invoice("ORD-M650"))
    assert rt.id == mouse.id and len(rt.state["docs"]) == 2
    assert db.load(ear)[2]["docs"] == []
    assert not any(e.get("binding") for e in rt.events)
    board = workbench(db.db)
    assert len(board["active"]) == 1 and not board["completed"]
    assert "ORD-M650" not in str(board)
    assert not any("耳机" in task["title"] for task in board["active"])


def test_amount_alone_does_not_commit_even_if_unique(db):
    purchase(db, "MX3")
    rt = Runtime(db, 0, model=scripted())
    rt.turn("核对凭证", rawfiles=invoice())
    assert len(rt.state["history_choices"]) == 1
    assert db.db.execute("SELECT count(*) FROM evidence").fetchone()[0] == 1


def test_same_amount_including_current_requires_confirmation(db):
    purchase(db,"MX3")
    current = purchase(db,"M650")
    rt = Runtime(db,current.id,model=scripted(call("verify"),"已核验"))
    rt.turn("核对凭证", rawfiles=invoice())
    choices = rt.state["history_choices"]
    assert len(choices) == 2
    assert db.db.execute("SELECT count(*) FROM evidence").fetchone()[0] == 2
    index = next(i for i,h in enumerate(choices,1) if h["id"] == current.id)
    rt.turn(f"第{index}笔", rawfiles=invoice())
    assert rt.id == current.id and len(rt.state["docs"]) == 2


def test_order_conflicting_amount_waits_for_user(db):
    purchase(db, "M650")
    rt = Runtime(db,0,model=scripted())
    rt.turn("核对凭证", rawfiles=invoice("ORD-M650",amount=199))
    assert rt.state["history_choices"] and not rt.state["docs"]
    assert db.db.execute("SELECT count(*) FROM evidence").fetchone()[0] == 1


def test_no_tasks_for_empty_chat_or_policy_question(db):
    rt = Runtime(db,0,model=scripted(call("policy",query="发票"),"已查到"))
    rt.turn("发票有什么规定")
    assert workbench(db.db) == {"active": [], "completed": []}


def test_unrelated_file_does_not_turn_a_search_into_a_purchase(db):
    rt = Runtime(db,0,model=scripted(call("products",query="耳机"),"选哪款？",
                                     call("verify"),"已核对"))
    rt.turn("选耳机")
    search = rt.id
    rt.turn("核对凭证",rawfiles=invoice("ORD-NEW"))
    assert rt.id != search
    assert db.load(search)[2]["docs"] == []
    assert len(workbench(db.db)["active"]) == 1


def test_amount_only_on_current_order_is_still_ambiguous(db):
    mouse = purchase(db, "M650")
    rt = Runtime(db,mouse.id,model=scripted())
    rt.turn("核对凭证",rawfiles=invoice())
    assert rt.state["history_choices"][0]["id"] == mouse.id
    assert len(rt.state["docs"]) == 1


def test_board_flags_stale_policy_snapshot(db, tmp_path):
    folder = tmp_path / "rules"
    folder.mkdir()
    policy = folder / "rule.txt"
    policy.write_text("演示规则一")
    rt = Runtime(db,0,model=scripted(call("verify"),"已核验"),policy_dir=folder)
    rt.turn("核对凭证",rawfiles=invoice("ORD-DEMO"))
    task = workbench(db.db,folder)["active"][0]
    assert task["status"] == "待补充" and not task["purchased"]
    assert set(task["missing"]) == {"支付","订单"}
    policy.write_text("演示规则二")
    stale = workbench(db.db,folder)["active"][0]
    assert "已过期" in stale["detail"] and stale["stale"]
    assert not stale["missing"] and not stale["verified"]
