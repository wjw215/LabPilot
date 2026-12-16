"""Functional checks with disposable local workspaces. No external accounts required."""
from local_model_stub import call, scripted, purchase_selected
import io
import json
import time
import threading
from contextlib import closing,contextmanager
from email.message import EmailMessage
from zipfile import ZipFile

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from labpilot import mailbox
from labpilot.local.__main__ import export
from labpilot.local.runtime import Runtime
from labpilot.local.model import DeepSeek
from labpilot.local.resources import Resources
from labpilot.local.store import Store
from labpilot.local.web import build


def client(root,**options):
    app=build(root,**options)
    return TestClient(app,base_url="http://127.0.0.1:8212",headers={"X-LabPilot":app.state.token})


def send(c,s,text,files=(),**kw):
    result=c.post("/api/run",data=dict(run="test",task=s["id"],rev=s["rev"],text=text,**kw),
                  files=[("files",(name,body.encode())) for name,body in files])
    assert result.status_code==200
    return [json.loads(x) for x in result.text.splitlines() if x.strip()][-1]


def approve(c,s):
    token=s["confirmation"]["id"]
    response=c.post("/api/confirm",json=dict(task=s["id"],session_id=s["session_id"],id=token,
                                           approve=True,operation_id="test-"+token))
    assert response.status_code==200,response.text
    return response.json()


def test_private_app(tmp_path):
    with client(tmp_path,model_factory=lambda *_: scripted("已核对")) as c:
        assert c.get("/api/state",headers={"Origin":"https://untrusted.invalid"}).status_code==403
        assert c.get("/api/state",headers={"Host":"other"}).status_code==403
        assert c.get("/api/state",headers={"X-LabPilot":"wrong"}).status_code==403
        assert "private-secret" not in c.post("/api/mail",json={"secret":"private-secret"}).text
        s=c.get("/api/state").json()
        files=[(kind+".txt",f"{kind} 金额: 10.00"+(" 订单号: ABC" if kind!="发票" else ""))
               for kind in ("订单","支付","发票")]
        v=send(c,s,"帮我核对凭证",files)["value"]
        assert v["report"]["issues"]
        assert send(c,s,"核对凭证")["kind"]=="error"
        doc=v["report"]["missing_refs"][0]
        assert c.post("/api/change/1",json=dict(rev=v["rev"],key=doc+100,action="confirm")).status_code==422
        v=c.post("/api/change/1",json=dict(rev=v["rev"],key=doc,action="confirm")).json()
        assert not v["report"]["issues"]
        assert c.post("/api/export/1",params=dict(rev=v["rev"])).status_code==409
        v=approve(c,v)
        blob=c.post("/api/export/1",params=dict(rev=v["rev"])).content
        assert len(ZipFile(io.BytesIO(blob)).namelist())==5
        v=c.post("/api/change/1",json=dict(rev=v["rev"],key=doc,action="edit",kind="发票",ref="BAD",cents=1000)).json()
        assert any("订单编号" in t for t in v["report"]["issues"])
        assert c.post("/api/export/1",params=dict(rev=v["rev"])).status_code==422
        assert c.post("/api/preferences",data={"text":"无线"}).json()[0]["text"]=="无线"
        assert c.delete("/api/preferences/1").json()==[]


def test_service_and_travel(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,model=scripted("已核对"))
        rt.turn("API 费用",rawfiles=[("充值.txt","充值金额: 200".encode()),
           ("账单.csv","月份,消费金额\n11,65\n12,35\n合计,100".encode()),
           ("发票.txt","发票号码: INV01\n金额: 100".encode())])
        assert rt.report()["paid_cents"]==10000 and not rt.report()["issues"]
        assert (export(rt).parent/"报销明细.xlsx").exists()
        rt=Runtime(db,0,model=scripted(call("new_case"),"已核对"))
        rt.turn("云算力",rawfiles=[("发票.txt","发票号码: INV01\n金额: 80".encode())])
        assert any("其他事项" in i for i in rt.report()["issues"])
        rt=Runtime(db,0,model=scripted(call("new_case"),"已核对"))
        rt.turn("差旅",rawfiles=[("行程单.txt",b"2026-01-02 2026-01-05"),
            ("高铁票.txt","2026-01-01 票价: 199".encode()),
            ("住宿发票.txt","2026-01-02 2026-01-04 住宿金额: 100".encode())])
        assert rt.report()["paid_cents"]==29900
        assert any("超出行程" in i for i in rt.report()["issues"])


def test_sdk_stream(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY","fake")
    events=[]
    def mock(req):
        assert json.loads(req.content)["stream"]
        parts=[{"tool_calls":[{"index":0,"id":"t1","type":"function","function":{"name":"policy","arguments":'{"query":'}}]},
               {"tool_calls":[{"index":0,"function":{"arguments":'"设备"}'}}]}]
        chunks=[dict(id="a",model="m",created=1,object="chat.completion.chunk",
                     choices=[dict(index=0,delta=delta,finish_reason="tool_calls" if i else None)])
                     for i,delta in enumerate(parts)]
        return httpx.Response(200,headers={"content-type":"text/event-stream"},
                 text="".join("data: "+json.dumps(x)+"\n\n" for x in chunks)+"data: [DONE]\n\n")
    model=DeepSeek(lambda *e:events.append(e),transport=httpx.MockTransport(mock))
    msg,_=model([dict(role="user",content="设备")],[])
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"])=={"query":"设备"}


def test_stop_and_resume(tmp_path):
    began=threading.Event()
    def model(emit,check):
        def run(*args):
            if began.is_set():
                return {"content":"已恢复"},{}
            began.set()
            for _ in range(200):
                check()
                time.sleep(.01)
            raise AssertionError()
        return run
    with client(tmp_path,model_factory=model) as c:
        s=c.get("/api/state").json()
        out=[]
        t=threading.Thread(target=lambda:out.append(send(c,s,"查询制度")))
        t.start()
        assert began.wait(2)
        c.post("/api/stop/test")
        t.join(4)
        assert out[0]["kind"]=="error" and "停止" in out[0]["value"]
        s=c.get("/api/state").json()
        assert s["pending"]=="查询制度"
        assert send(c,s,s["pending"])["value"]["pending"]==""


def test_resources(tmp_path,monkeypatch):
    folder=tmp_path/"in"
    folder.mkdir()
    (folder/"订单.txt").write_text("订单号: X")
    r=Resources(folder)
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,resources=r,model=scripted(call("handoff",target="报销"),call("files",query=" "),"已找到",call("mail"),"请选择","已核对"))
        rt.turn("查文件夹")
        p=rt.cards[-1][1]
        assert r.accept(rt.id,p["token"],["0"])[0][0]=="订单.txt"
        with pytest.raises(HTTPException):
            r.accept(rt.id,p["token"],["0"])
        raw_item="发票 金额: 30".encode()
        reads=[]
        class IMAP:
            def uid(self,op,mid,q,*args):
                if op=="SEARCH":
                    assert mid=="SINCE" and args[0]=="BEFORE"
                    return "OK",[b"3 4"]
                if "HEADER" in q:
                    return "OK",[(b"",b"Subject: private\n")]
                if "BODYSTRUCTURE" in q:
                    part=b'("TEXT" "PLAIN" NIL NIL NIL "8BIT" %d 1 NIL ("ATTACHMENT" ("FILENAME" "secret.txt")) NIL NIL)'%len(raw_item)
                    return "OK",[b'1 (UID 3 BODYSTRUCTURE (("TEXT" "PLAIN" NIL NIL NIL "7BIT" 10 1)'+part+part+b' "MIXED"))']
                assert "BODY.PEEK[2]" in q
                reads.append(mid)
                return "OK",[(b"1 (UID 3 BODY[2]<0>",raw_item)]
        @contextmanager
        def opened(account):
            yield IMAP(),b"1"
        monkeypatch.setattr(mailbox,"opened",opened)
        r.connect("test@qq.com","secret")
        rt.turn("查邮箱")
        assert not reads
        p=rt.cards[-1][1]
        assert "private" not in db.db.execute("SELECT body FROM dialogue ORDER BY id DESC").fetchone()[0]
        items=r.attachments(rt,p["token"],["3"])
        assert not reads and len(items["items"])==2
        page=r.stage(rt,items["token"],["3:2"])
        assert not db.db.execute("SELECT * FROM file_store").fetchall()
        raw=r.reviewed(rt,page["token"],[])
        with pytest.raises(HTTPException):
            r.reviewed(rt,page["token"],[])
        assert not db.db.execute("SELECT * FROM synced").fetchall()
        rt.turn("核对凭证",rawfiles=raw)
        assert [row[0] for row in db.db.execute("SELECT mid FROM synced")]==[b"3:2"]
        page=r.preview(rt,"mail")
        assert [m["id"] for m in r.attachments(rt,page["token"],["3"])["items"]]==["3:3"]
        assert "secret.txt" not in str(list(db.db.iterdump()))
        assert reads==[b"3"] and rt.report()["totals"]["发票"]==3000
        r.disconnect()


def test_disambiguation(tmp_path,monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,model=scripted(call("products",query="无线鼠标"),"请选择"))
        rt.turn("推荐无线鼠标")
        original=rt.inspect()["candidates"][1]
        first=rt.state["display"]
        rt.model=scripted(call("products",query="无线鼠标",max_yuan=(original["reference_cents"]-1)/100),"请选择")
        rt.turn("和第二款类似，便宜一点")
        assert all(x["reference_cents"]<original["reference_cents"] for x in rt.inspect()["candidates"])
        other=Runtime(db,0,model=scripted(purchase_selected,"完成"))
        other.turn("上次第一款")
        assert other.cards[0][0]=="displays"
        other.turn(f"列表{first} 我买了第二款")
        assert other.id==rt.id and other.state["reported_purchase"]==original
        second=Runtime(db,0,model=scripted(call("products",query="无线鼠标"),"请选择",purchase_selected,"已记录"))
        second.turn("推荐无线鼠标")
        second.turn("买了第一款")
        third=Runtime(db,0,model=scripted(call("search_cases",query="鼠标",intent="resume")))
        third.turn("之前买的鼠标发票到了",rawfiles=[("发票.txt",b"test")])
        assert third.cards[0][0]=="history" and not third.state["docs"]


def test_spreadsheet_and_parallel_read(tmp_path,monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    buf=io.BytesIO()
    with ZipFile(buf,"w") as book:
        book.writestr("xl/worksheets/sheet1.xml",'''<worksheet><sheetData>
          <row><c r="B1" t="inlineStr"><is><t>消费金额</t></is></c></row>
          <row><c r="B2"><v>16.5</v></c></row><row><c r="B3"><v>8</v></c></row>
        </sheetData></worksheet>''')
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,model=scripted("已核对"))
        rt.turn("云算力报销",rawfiles=[("账单.xlsx",buf.getvalue())])
        assert rt.report()["paid_cents"]==2450
        calls=[{"id":k,"function":{"name":k,"arguments":json.dumps({"query":"无线鼠标"})}}
               for k in ("products","policy")]
        steps=iter([({"tool_calls":calls},{}),({"content":"已查到"}, {})])
        rt=Runtime(db,0,model=lambda *_:next(steps))
        rt.turn("按规定推荐无线鼠标")
        assert rt.state["policy"] and rt.state["display"]
        assert rt.invoke("select",{"sku":rt.inspect()["candidates"][0]["sku"]})==rt.state["selected"]
        with pytest.raises(HTTPException):
            rt.invoke("select",{"sku":"missing"})


def test_retired_mode_never_sends_to_model(tmp_path):
    with client(tmp_path,model_factory=lambda *_: pytest.fail("unexpected call")) as c:
        s=c.get("/api/state").json()
        res=c.post("/api/run",data=dict(task=s["id"],rev=s["rev"],text="私密",run="old",cloud=False))
        assert res.status_code==422 and "刷新" in res.text


def test_missing_key_is_an_error(tmp_path,monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY",raising=False)
    monkeypatch.setattr("labpilot.local.model.read_key",lambda: "")
    with client(tmp_path) as c:
        s=c.get("/api/state").json()
        result=send(c,s,"推荐鼠标")
        assert result["kind"]=="error" and "DEEPSEEK_API_KEY" in result["value"]
        assert not c.get("/api/state").json()["messages"]
