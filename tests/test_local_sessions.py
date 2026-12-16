"""Session navigation and cross-case isolation. All inputs are synthetic."""
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi import HTTPException

from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from local_model_stub import call, scripted
from test_context_memory import purchase
from test_local_web import client, send


def test_resume_invoice_then_return_to_original_display(tmp_path,monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE", raising=False)
    with closing(Store(tmp_path,interactive=False)) as db:
        mouse=purchase(db)
        rt=Runtime(db,0,model=scripted(call("products",query="耳机"),"耳机列表"))
        rt.turn("选个耳机")
        sid,ear,display=rt.session_id,rt.id,rt.state["display"]
        sku=db.products(ear,display)[1]["sku"]
        rt.model=scripted(call("search_cases",query="鼠标"))
        invoice=[("发票.txt","发票 金额: 179.00".encode())]
        rt.turn("上次鼠标的发票到了",rawfiles=invoice)
        assert rt.id==ear and not rt.state["docs"]
        rt.model=scripted(call("verify"),"鼠标发票已收到")
        rt.turn("第一笔",rawfiles=invoice)
        assert rt.id==mouse.id and len(rt.state["docs"])==2 and rt.session_id==sid
        rt=Runtime(db,session_id=sid,model=scripted(call("switch_case",case_id=ear),
                                                   call("select",sku=sku),"已选"))
        rt.turn("回到耳机，还是选第二款吧")
        assert rt.id==ear and rt.state["agent"]=="采购" and rt.state["display"]==display
        assert rt.state["selected"]["sku"]==sku and not rt.state["docs"]
        prompt=json.dumps(rt.messages("继续"),ensure_ascii=False)
        assert "ORD-MX3" not in prompt and "鼠标发票已收到" not in prompt
        assert [r[0] for r in db.db.execute("SELECT task FROM dialogue WHERE session_id=? ORDER BY id",
                                            (sid,))]==[ear,ear,mouse.id,ear]
        assert not db.db.execute("SELECT 1 FROM dialogue WHERE session_id=?",(mouse.session_id,)).fetchone()


def test_new_case_and_switch_scope(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        private=purchase(db)
        rt=Runtime(db,0,model=scripted("先考虑耳机"))
        rt.turn("想买耳机")
        first=rt.id
        rt.model=scripted(call("start_case",target="采购"),"开始挑键盘")
        rt.turn("另外开一笔选键盘")
        assert rt.id!=first and rt.session_id==first and len(rt.state["history"])==2
        rt=Runtime(db,session_id=first)
        rt.messages("切换")
        with pytest.raises(HTTPException):
            rt.invoke("switch_case",dict(case_id=private.id))
        for mode in ("has_uploads","read_only","changed_case"):
            setattr(rt,mode,True)
            with pytest.raises(HTTPException):
                rt.invoke("switch_case",dict(case_id=first))
            setattr(rt,mode,False)


def switch(c,s,target,**kw):
    return c.post("/api/focus",json=dict(session_id=s["session_id"],task=s["id"],
                   focus_version=s["focus_version"],rev=s["rev"],target=target,**kw))


def test_stale_tab_even_after_switching_back(tmp_path):
    with client(tmp_path,model_factory=lambda *_: scripted("已完成")) as c:
        s=c.get("/api/state").json()
        a=send(c,s,"第一笔")["value"]
        b=switch(c,a,0).json()
        assert b["session_id"]==a["session_id"] and b["id"]!=a["id"] and a["case_id"] is b["case_id"] is None
        assert switch(c,b,a["id"],target_rev=a["rev"]+1).status_code==409
        back=switch(c,b,a["id"],target_rev=a["rev"]).json()
        assert back["rev"]==a["rev"] and back["focus_version"]==a["focus_version"]+2
        assert switch(c,a,0).status_code==409
        assert send(c,a,"旧窗口",session_id=a["session_id"],focus_version=a["focus_version"])["kind"]=="error"
        new=c.post("/api/new").json()
        shared=switch(c,new,a["id"]).json()
        assert not shared["messages"] and shared["id"]==a["id"]
        assert len(shared["history"])==2
        assert c.get("/api/state",params=dict(session_id=a["session_id"])).json()["messages"]==a["messages"]


def test_shared_case_drops_stale_summary_and_rejects_old_write(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        a=purchase(db)
        a.state["summary"]="实付为旧金额"
        a.checkpoint()
        b=Runtime(db,0)
        b.focus(a.id)
        assert not b.state.get("summary")
        b.state["reported_purchase"]["reported_paid_cents"]=19000
        b.checkpoint()
        with pytest.raises(HTTPException) as error:
            a.checkpoint()
        assert error.value.status_code==409
        fresh=Runtime(db,session_id=a.session_id)
        assert fresh.state["reported_purchase"]["reported_paid_cents"]==19000
        assert db.db.execute("SELECT reported_paid_cents FROM purchases WHERE id=?",(a.id,)).fetchone()[0]==19000
        assert not fresh.state.get("summary")


def test_upgrade_legacy_chat_is_repeatable(tmp_path):
    old=dict(agent="采购",docs=[],selected=None,display=None,policy=[],status="就绪",
             history=[dict(role="user",content="鼠标")],summary="已选",pending="")
    with closing(sqlite3.connect(tmp_path/"local.sqlite3")) as db,db:
        db.executescript("""CREATE TABLE tasks(id INTEGER PRIMARY KEY, rev INTEGER DEFAULT 0, state TEXT NOT NULL);
            CREATE TABLE dialogue(id INTEGER PRIMARY KEY,task INTEGER,body TEXT);
            INSERT INTO dialogue VALUES(5,12,'{}');""")
        db.execute("INSERT INTO tasks VALUES(12,7,?)",(json.dumps(old),))
    for _ in range(2):
        with closing(Store(tmp_path,interactive=False)) as store:
            assert store.load(12,session_id=12)==(12,7,old)
            assert "summary" not in store.load(12)[2]
            assert tuple(store.db.execute("SELECT task,session_id FROM dialogue").fetchone())==(12,12)
            assert store.db.execute("SELECT count(*) FROM sessions").fetchone()[0]==1
            assert not store.db.execute("PRAGMA foreign_key_check").fetchall()


def test_two_displays_resolve_case_before_ordinal(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,0)
        def display(topic,count):
            items=[dict(sku=topic+str(i),title=topic,spec="示例",reference_cents=1900)
                   for i in range(1,count+1)]
            rt.state.update(query=topic,agent="采购",display=db.snapshot(rt.id,items))
            rt.checkpoint()
            return rt.id
        ear=display("耳机",2)
        rt.focus(0)
        keyboard=display("键盘",1)
        rt.model=scripted(call("switch_case",case_id=ear),call("select",sku="耳机2"),"已选")
        rt.turn("之前的耳机还是选第二款吧")
        assert rt.id==ear and rt.state["selected"]["sku"]=="耳机2"
        assert db.load(keyboard)[2]["selected"] is None


def test_pending_work_owned_by_original_chat(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        a=purchase(db)
        b=Runtime(db,0)
        a.state["pending"]="未完成的操作"
        a.checkpoint()
        with pytest.raises(HTTPException) as error:
            b.focus(a.id)
        assert error.value.status_code==409
        assert Runtime(db,session_id=b.session_id).id==b.id
        a.focus(0)
        a.focus(1)
        assert a.state["pending"]=="未完成的操作"


def test_pin_rename_delete_preserve_other_chats_and_case(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        a=purchase(db)
        a.state["summary"]="仅属于第一段对话"
        a.checkpoint()
        db.archive(a.id,"测试输入","测试回复",[],session_id=a.session_id)
        b=Runtime(db,0)
        b.focus(a.id)
        db.archive(b.id,"独立消息","独立回复",[],session_id=b.session_id)
    with client(tmp_path) as c:
        def chat():
            return c.get("/api/state",params=dict(session_id=b.session_id)).json()
        path=f"/api/sessions/{a.session_id}"
        rev=chat()["history"][1]["revision"]
        assert c.patch(path,json=dict(revision=rev,title="  ")).status_code==422
        updated=c.patch(path,json=dict(revision=rev,title="鼠标报销",pinned=True)).json()[0]
        assert updated["title"]=="鼠标报销" and updated["pinned"] and chat()["history"][0]==updated
        assert c.delete(path,params=dict(revision=rev)).status_code==409
        assert c.delete(path,params=dict(revision=updated["revision"])).status_code==200
        assert c.get("/api/state",params=dict(session_id=a.session_id)).status_code==404
        assert chat()["messages"][0]["text"]=="独立消息" and len(chat()["docs"])==1
        assert chat()["purchase"]["sku_id"]=="MX3"
        assert len(chat()["history"])==1
        with closing(Store(tmp_path,interactive=False)) as db:
            for table in ("session_cases","dialogue"):
                assert not db.db.execute(f"SELECT 1 FROM {table} WHERE session_id=?",(a.session_id,)).fetchone()
            assert not db.db.execute("PRAGMA foreign_key_check").fetchall()


def test_delete_last_never_reuses_id_or_locks_case(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        a=purchase(db)
        a.state["pending"]="中断的核验"
        a.checkpoint()
    with client(tmp_path) as c:
        h=c.get("/api/state").json()["history"][0]
        assert c.delete(f"/api/sessions/{h['id']}",params=dict(revision=h["revision"])).json()==[]
        fresh=c.get("/api/state").json()
        assert fresh["session_id"]>h["id"]
        assert not switch(c,fresh,a.id).json()["pending"]
