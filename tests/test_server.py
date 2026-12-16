"""Real HTTP routing and SQLite storage, scripted model, disposable accounts only."""
import io
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from labpilot.server.accounts import Accounts, digest
from labpilot.server.app import build
from labpilot.server.leases import Limits
from local_model_stub import call, scripted
from test_local_web import send, approve

HOST = "https://lab.example.org"
PASSWORD = "test-password-0123"


def login(client, name="alice"):
    page = client.post("/login", data={"username":name, "password":PASSWORD}, headers={"Origin":HOST})
    assert page.status_code == 200 and f'name="lp-user" content="{name}"' in page.text
    client.headers["X-LabPilot"] = re.search('name="lp" content="([^"]+)"', page.text)[1]
    return page.history[0].headers["set-cookie"]


@pytest.fixture
def users(tmp_path):
    accounts = Accounts(tmp_path)
    for user in ("alice", "bob"):
        accounts.manage("add-user", user, PASSWORD)
    return accounts


def test_account_lifecycle_and_browser_boundary(tmp_path, users):
    with pytest.raises(ValueError):
        build(tmp_path, "http://lab.example.org")
    with pytest.raises(ValueError):
        users.manage("add-user", "../bob", PASSWORD)
    with TestClient(build(tmp_path,HOST), base_url=HOST) as c:
        assert c.get("/").url.path == "/login"
        assert c.get("/api/state").status_code == 401
        assert c.post("/api/run",data={"task":1}).status_code == 401
        data = dict(username="alice", password=PASSWORD)
        assert c.post("/login",data=data).status_code == 403
        cookie = login(c)
        assert all(s in cookie for s in ("HttpOnly", "Secure", "SameSite=strict", "Path=/"))
        raw = c.cookies["__Host-labpilot"]
        assert users.identify(raw)[1] == "alice"
        with closing(users.connect()) as db:
            assert db.execute("SELECT token FROM logins").fetchone()[0] == digest(raw)
            assert len(set(db.execute("SELECT verifier FROM users"))) == 2
        for headers in ({"Origin":"https://other.example.org"}, {"Host":"invalid"}, {"X-Labpilot":"wrong"}):
            assert c.get("/api/state",headers=headers).status_code == 403
        assert c.post("/logout").status_code == 200 and users.identify(raw) is None
        assert c.get("/api/state").status_code == 401
        login(c)
        users.manage("disable","alice")
        assert c.get("/api/state").status_code == 401
        assert c.post("/login",data=data,headers={"Origin":HOST}).status_code == 401
        users.manage("enable","alice")
        login(c)
        users.manage("reset-password","alice","replacement_password")
        assert c.get("/api/state").status_code == 401
        assert c.post("/login",data=data,headers={"Origin":HOST}).status_code == 401
        login(c,"bob")
        with closing(users.connect()) as db, db:
            db.execute("UPDATE logins SET expires=0")
        assert c.get("/api/state").status_code == 401


def test_login_budget(tmp_path, users):
    with TestClient(build(tmp_path,HOST),base_url=HOST) as c:
        for status in [401]*5+[429]:
            result=c.post("/login",headers={"Origin":HOST},data=dict(username="alice",password="invalid-password"))
            assert result.status_code==status and "invalid-password" not in result.text
        login(c,"bob")


def test_private_files_and_equal_case_ids(tmp_path, users):
    app=build(tmp_path,HOST,model_factory=lambda *_: scripted("已核对"))
    with TestClient(app,base_url=HOST) as c:
        login(c)
        a=c.get("/api/state").json()
        assert c.post("/api/preferences",data={"text":"只选静音轴"}).status_code==200
        files=[(kind+".txt",f"{kind} 金额: 10.00"+(" 订单号: ABC" if kind!="发票" else ""))
               for kind in ("订单","支付","发票")]
        v=send(c,a,"核对我的凭证",files)["value"]
        doc=v["report"]["missing_refs"][0]
        v=c.post("/api/change/1",json=dict(rev=v["rev"],key=doc,action="confirm")).json()
        v=approve(c,v)
        blob=c.post("/api/export/1",params={"rev":v["rev"]}).content
        assert len(ZipFile(io.BytesIO(blob)).namelist())==5
        other=c.post("/api/new").json()
        alice_token=c.headers["X-LabPilot"]
        login(c,"bob")
        assert c.get("/api/state",headers={"X-LabPilot":alice_token}).status_code==403
        b=c.get("/api/state").json()
        assert b["id"]==a["id"]==1 and not any(b[k] for k in ("docs","messages","preferences","trace"))
        assert c.get("/api/state?user_id=alice&task=1",headers={"X-User":"alice"}).json()==c.get("/api/state?task=1").json()
        assert c.get("/api/state",params={"session_id":other["session_id"]}).status_code==404
        assert c.delete(f'/api/sessions/{other["session_id"]}?revision=0').status_code==404
        assert c.post("/api/export/1",params={"rev":b["rev"]}).status_code==409
        assert c.post("/api/change/1",json=dict(rev=b["rev"],key=doc,action="detach")).status_code==422
        assert c.delete("/api/preferences/1").json()==[]
        login(c,"alice")
        restored=c.get("/api/state?task=1").json()
        assert restored["preferences"][0]["text"]=="只选静音轴" and restored["docs"]==v["docs"]
    stores=list((tmp_path/"users").glob("*/local.sqlite3"))
    assert len(stores)==2 and not (tmp_path/"local.sqlite3").exists()
    counts=[]
    for dbfile in stores:
        with closing(sqlite3.connect(dbfile)) as db:
            counts.append(db.execute("SELECT count(*) FROM file_store").fetchone()[0])
    assert sorted(counts)==[0,3]


def test_concurrent_windows_and_user_scoped_stop(tmp_path, users):
    started,release=threading.Event(),threading.Event()
    def wait(*_):
        started.set()
        assert release.wait(8)
        return "完成"
    limits=Limits(total=2,per_user=1)
    app=build(tmp_path,HOST,limits=limits,model_factory=lambda *_: scripted(wait))
    with TestClient(app,base_url=HOST) as a, ThreadPoolExecutor(1) as pool:
        b=TestClient(app,base_url=HOST)
        login(a)
        login(b,"bob")
        first=a.post("/api/new").json()
        second=a.post("/api/new").json()
        b.post("/api/new")
        job=pool.submit(send,a,first,"帮我查键盘")
        try:
            assert started.wait(4)
            for case,status in [(first,409),(second,429)]:
                assert a.post("/api/run",data=dict(run="new",task=case["id"],rev=0,text="重复")).status_code==status
            assert a.post("/api/change/1",json=dict(action="detach",key=1,rev=0)).status_code==409
            assert b.post("/api/stop/test").status_code==200
            assert send(b,{"id":1,"rev":0},"记住：鼠标")["kind"]=="done"
        finally:
            release.set()
            b.close()
        assert job.result()["kind"]=="done"
        assert not limits.held
        assert send(a,second,"记住：键盘")["kind"]=="done"


def test_mail_account_is_private_and_logout_disconnects(tmp_path,users,monkeypatch):
    monkeypatch.setattr("labpilot.mailbox.check_account",lambda account: None)
    app=build(tmp_path,HOST)
    with TestClient(app,base_url=HOST) as a:
        b=TestClient(app,base_url=HOST)
        try:
            login(a)
            login(b,"bob")
            secret="test-only-mail-secret"
            assert a.post("/api/mail",json=dict(address="alice@qq.com",secret=secret)).status_code==200
            assert b.get("/api/state").json()["account"]==""
            assert b.delete("/api/mail").status_code==200
            state=a.get("/api/state")
            assert state.json()["account"]=="alice@qq.com" and secret not in state.text
            assert a.post("/logout").status_code==200
            login(a)
            assert a.get("/api/state").json()["account"]==""
        finally:
            b.close()


def test_mail_private_between_two_logins_of_one_user(tmp_path,users,monkeypatch):
    monkeypatch.setattr("labpilot.mailbox.check_account",lambda account: None)
    app=build(tmp_path,HOST)
    with TestClient(app,base_url=HOST) as a,TestClient(app,base_url=HOST) as b:
        login(a)
        login(b)
        assert a.post("/api/mail",json=dict(address="user@qq.com",secret="example")).status_code==200
        assert b.get("/api/home").json()["account"]==""
        assert a.get("/api/home").json()["account"]=="user@qq.com"
