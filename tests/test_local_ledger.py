"""Purchase facts, independent claims and the upgrade from pre-ledger databases."""
from contextlib import closing
import json
import sqlite3
from zipfile import ZipFile

import pytest
from fastapi import HTTPException

from labpilot.local.history import ranked, SearchCases
from labpilot.local.ledger import records
from labpilot.local.package import export
from labpilot.local.resources import AuthorizedFiles
from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from local_model_stub import call, scripted
from test_local_web import client, approve


ITEM = dict(title="罗技无线鼠标", sku="M650", spec="无线", reference_cents=19900)
DETAILS = dict(quantity=2, reported_paid_cents=35800, purchase_date="2025-01-18", order_no="001-A")


def selected(db):
    rt=Runtime(db, 0)
    rt.state.update(agent="采购", selected=ITEM, display=db.snapshot(rt.id,[dict(ITEM,sku="M1"),ITEM]))
    rt.checkpoint()
    return rt


def attachments(total="358.00",order="001-A"):
    return [(t+".txt",f"{t}\n订单号: {order}\n金额: {total}".encode()) for t in ("支付","发票","订单")]


def test_purchase_resume_by_order_without_receipts(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=selected(db)
        assert records(db.db,rt.id)==dict(purchase=None,reimbursement=None)
        text="第二款我在2025-01-18买了2个，共付358元，订单号001-A"
        purchase=call("record_purchase",statement=text,sku="M650",**DETAILS)
        rt.model=scripted(purchase,"已记下",purchase,"已记下")
        rt.turn(text)
        rt.turn(text)
        book=records(db.db,rt.id)
        assert book["reimbursement"]["status"]=="待补充"
        assert dict(book["purchase"],**DETAILS)==book["purchase"]
        assert db.db.execute("SELECT count(*) FROM purchases").fetchone()[0]==1
        assert db.db.execute("SELECT paid FROM case_index").fetchone()[0] is None
    with closing(Store(tmp_path,interactive=False)) as db:
        query=SearchCases(query="鼠标",intent="resume",order_ref="001-A",paid_cents=35800,start_date="2025-01-18")
        old=ranked(db.db,0,query,"鼠标订单001-A 实付358")
        assert old["can_resume"] and old["items"][0]["paid_cents"] is None
        assert old["items"][0]["reported_paid_cents"]==35800
        rt=Runtime(db,0,model=scripted(call("search_cases",order_ref="001-A",intent="resume")))
        rt.turn("订单001-A 的发票开出来了",rawfiles=attachments())
        assert not db.db.execute("SELECT 1 FROM evidence").fetchone()
        rt.model=scripted(call("verify"),"核对完成")
        rt.turn("第一笔",rawfiles=attachments())
        claim=records(db.db,rt.id)["reimbursement"]
        assert claim["purchase_id"]==book["purchase"]["id"] and claim["verified_cents"]==35800
        assert claim["status"]=="材料齐全"
        assert db.db.execute("SELECT count(*) FROM evidence WHERE reimbursement_id=? AND source='本地上传'",(rt.id,)).fetchone()[0]==3
        with ZipFile(export(rt)) as bundle:
            assert json.loads(bundle.read("清单.json"))["purchase"]["order_no"]=="001-A"
        key=rt.state["docs"][0]
        rt.detach(key)
        assert db.db.execute("SELECT reimbursement_id FROM evidence WHERE id=?",(key,)).fetchone()[0] is None
        assert records(db.db,rt.id)["reimbursement"]["verified_cents"] is None


def test_unsubstantiated_fields_and_conflicting_purchase(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=selected(db)
        rt.state["pending"]="我买了第二款"
        for extra in [dict(reported_paid_cents=19900),dict(order_no="invented")]:
            with pytest.raises(HTTPException):
                rt.invoke("record_purchase",dict(sku="M650",statement=rt.state["pending"],**extra))
        assert not rt.state.get("reported_purchase")
        rt.state["pending"]=""
        rt.register_purchase(ITEM,DETAILS)
        rt.checkpoint()
        rt.model=scripted(call("verify"),"需核对")
        rt.turn("给这笔补材料",rawfiles=attachments("357","001-B"))
        report=rt.report()
        assert any("登记实付" in issue for issue in report["issues"])
        assert any("登记订单号" in issue for issue in report["issues"])
        assert records(db.db,rt.id)["reimbursement"]["verified_cents"] is None
        with pytest.raises(HTTPException):
            export(rt)


@pytest.mark.parametrize("category",["差旅","云算力","API 服务"])
def test_standalone_claim_and_mail_source(tmp_path,category):
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,0,model=scripted("记录"))
        files=AuthorizedFiles(rt.id)
        files.mail_keys.append(("scope",b"1"))
        files.append(attachments()[0])
        rt.turn("核对费用",rawfiles=files,expense_type=category)
        book=records(db.db,rt.id)
        assert book["purchase"] is None and book["reimbursement"]["purchase_id"] is None
        assert book["reimbursement"]["category"]==category
        assert db.db.execute("SELECT source FROM evidence").fetchone()[0]=="邮箱"
        rt2=selected(db)
        rt2.register_purchase(ITEM,DETAILS)
        rt2.state["docs"]=rt.state["docs"]
        with pytest.raises(HTTPException):
            rt2.checkpoint()
        assert records(db.db,rt2.id)==dict(purchase=None,reimbursement=None)
        assert db.db.execute("SELECT reimbursement_id FROM evidence").fetchone()[0]==rt.id


def test_legacy_database_reopens_without_assuming_price(tmp_path):
    with closing(sqlite3.connect(tmp_path/"local.sqlite3")) as db,db:
        db.executescript("""
          CREATE TABLE tasks(id INTEGER PRIMARY KEY,rev INTEGER DEFAULT 0,state TEXT NOT NULL);
          CREATE TABLE evidence(id INTEGER PRIMARY KEY,sha TEXT UNIQUE,name TEXT,raw BLOB,parsed TEXT);
          CREATE TABLE links(evidence INTEGER PRIMARY KEY,task INTEGER NOT NULL);
          INSERT INTO links VALUES(7,4);""")
        db.execute("INSERT INTO evidence VALUES(7,'old','old.txt',?,?)",(b'untouched',json.dumps(dict(kind="支付",cents=17900))))
        db.execute("INSERT INTO tasks VALUES(4,3,?)",(json.dumps(dict(agent="报销",docs=[7],reported_purchase=ITEM,status="待核对")),))
    for _ in range(2):
        with closing(Store(tmp_path,interactive=False)) as db:
            book=records(db.db,4)
            assert book["purchase"]["reported_paid_cents"] is None and book["purchase"]["quantity"] is None
            assert book["reimbursement"]["purchase_id"]==4 and book["reimbursement"]["verified_cents"] is None
            assert tuple(db.db.execute("SELECT reimbursement_id,source,raw FROM evidence").fetchone())==(4,"未知",b'untouched')
            assert not db.db.execute("PRAGMA foreign_key_check").fetchall()
            assert db.load(4)[1]==3


def test_web_edits_and_explicit_settlement(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=selected(db)
    with client(tmp_path) as c:
        path=f"/api/purchase/{rt.id}"
        params=dict(rev=rt.rev,sku="M650",**DETAILS)
        for bad in (dict(quantity=0),dict(purchase_date="2025-02-31"),dict(reported_paid_cents=-5)):
            assert c.post(path,json={**params,**bad}).status_code==422
        assert c.post(path,json={**params,"sku":"OTHER"}).status_code==409
        data=c.post(path,json=params).json()
        assert data["case_id"] is None and data["purchase"] is None
        data=approve(c,data)
        assert data["reimbursement"]["status"]=="待补充" and data["purchase"]["quantity"]==2
        assert c.post(path,json=params).status_code==409
        assert c.post("/api/reimbursement/1",json=dict(rev=data["rev"],received=False)).status_code==409
        with closing(Store(tmp_path,interactive=False)) as db:
            rt=Runtime(db,rt.id,model=scripted(call("verify"),"核对完成"))
            rt.turn("补材料",rawfiles=attachments())
        r=c.post(path,json={**params,"rev":rt.rev,"reported_paid_cents":37900}).json()
        r=approve(c,r)
        assert r["reimbursement"]["verified_cents"] is None and r["report"]["issues"]
        r=c.post(path,json={**params,"rev":r["rev"]}).json()
        r=approve(c,r)
        assert r["reimbursement"]["verified_cents"]==35800
        for flag,status in [(True,"已完成"),(False,"材料齐全")]:
            r=c.post("/api/reimbursement/1",json=dict(rev=r["rev"],received=flag)).json()
            r=approve(c,r)
            assert r["reimbursement"]["status"]==status
