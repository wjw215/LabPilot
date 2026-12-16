"""Local case retrieval. The model proposes search fields, never a destination ID."""
import json
import os
import unicodedata
from datetime import date
from typing import Literal
from functools import lru_cache

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SearchCases(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(default="", max_length=100, description="仅填商品名、品牌、型号或服务名称，去掉叙述性词语")
    sku: str = Field(default="", max_length=100)
    order_ref: str = Field(default="", max_length=100, description="仅限用户明确给出的订单号")
    paid_cents: int | None = Field(default=None, gt=0, description="明确的实际支付额，单位分，不是报价")
    start_date: str | None = None
    end_date: str | None = None
    missing_document: str | None = Field(default=None, max_length=16, description="例如发票，作为排序线索")
    intent: Literal["inspect", "list", "resume"] = Field(default="inspect", description="查询缺件或进度用 inspect，列表用 list，明确继续办理用 resume")
    latest: bool = Field(default=False, description="仅用户说上次、最近一次等时设置，按订单或支付日期排序")

    @model_validator(mode="after")
    def check_dates(self):
        for day in (self.start_date,self.end_date):
            if day and date.fromisoformat(day).isoformat()!=day:
                raise ValueError("日期格式 YYYY-MM-DD")
        if self.start_date and self.end_date and self.start_date>self.end_date:
            raise ValueError("起止日期颠倒")
        return self


def norm(text):
    return "".join(c for c in unicodedata.normalize("NFKC",text).casefold() if c.isalnum())


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS case_index(
        task INTEGER PRIMARY KEY, rev INTEGER, title TEXT, product TEXT, sku TEXT,
        paid INTEGER, dates TEXT, refs TEXT, kinds TEXT, status TEXT, category TEXT,
        doc_count INTEGER, purchased INTEGER);
    CREATE INDEX IF NOT EXISTS case_sku ON case_index(sku);
    CREATE INDEX IF NOT EXISTS case_paid ON case_index(paid);
    """)
    with db:
        for row in db.execute("""SELECT t.id,t.rev,t.state FROM tasks t LEFT JOIN case_index i
                           ON i.task=t.id WHERE i.rev IS NULL OR i.rev!=t.rev"""):
            state=json.loads(row["state"])
            if state.get("registered"):
                from .sessions import hydrate
                state=hydrate(db,None,row["id"],row["rev"],state)
            index_case(db,row["id"],row["rev"],state)


def index_case(db,key,rev,state):
    docs=[json.loads(db.execute("SELECT parsed FROM evidence WHERE id=?",(i,)).fetchone()[0])
          for i in state["docs"]]
    purchase=state.get("reported_purchase") or {}
    title=purchase.get("title") or state.get("case_title") or state.get("query") or state.get("label") or "未命名事项"
    sku=purchase.get("sku","")
    fields=[title,sku,purchase.get("spec",""),state.get("category","")]
    if not purchase:
        fields.extend(d.get("merchant","") for d in docs)
    payments=[d.get("cents") for d in docs if d["kind"]=="支付"]
    paid=sum(payments) if payments and all(payments) else None
    dates=sorted({day for d in docs if d["kind"] in ("订单","支付") for day in d.get("dates",[])})
    refs=sorted({d["ref"].strip().casefold() for d in docs if d.get("ref")})
    if purchase.get("purchase_date"):
        dates=sorted(set(dates) | {purchase["purchase_date"]})
    if purchase.get("order_no"):
        refs=sorted(set(refs) | {purchase["order_no"].casefold()})
    kinds=sorted({d["kind"] for d in docs})
    db.execute("""INSERT OR REPLACE INTO case_index VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (key,rev,title[:90]," ".join(fields),sku,paid,json.dumps(dates),json.dumps(refs),
         json.dumps(kinds),state["status"],state.get("category","设备耗材"),len(docs),int(bool(purchase))))


def mentions_id(identifier, text):
    """Permit adjacent Chinese prose, but never only part of an ASCII model code."""
    token = unicodedata.normalize("NFKC", identifier).strip().casefold()
    if not token:
        return False
    text = unicodedata.normalize("NFKC", text).casefold()
    start = text.find(token)
    while start >= 0:
        end = start + len(token)
        adjacent = text[max(start-1, 0):start] + text[end:end+1]
        if not any(c.isascii() and c.isalnum() for c in adjacent):
            return True
        start = text.find(token, start+1)
    return False


def grams(text):
    return {text[i:i+2] for i in range(len(text)-1)}


@lru_cache(maxsize=64)
def vector(cache,text):
    from .products import encoder
    return next(encoder(cache).query_embed(text))


def matches_fields(term, fields):
    # A brand and a category may be separated by a model number in the title.
    if not term:
        return False
    reachable = {0}
    for start in range(len(term)):
        if start in reachable:
            for end in range(start + 2, len(term) + 1):
                if any(term[start:end] in field for field in fields):
                    reachable.add(end)
    return len(term) in reachable


def ranked(db,exclude,request,original):
    conditions=["task!=?"]
    values=[exclude]
    if request.sku:
        conditions.append("i.sku=? COLLATE NOCASE")
        values.append(request.sku)
    if request.paid_cents is not None:
        conditions.append("coalesce(paid,p.reported_paid_cents)=?")
        values.append(request.paid_cents)
    if request.order_ref:
        conditions.append("EXISTS(SELECT 1 FROM json_each(refs) WHERE value=?)")
        values.append(request.order_ref.strip().casefold())
    term=norm(request.query)
    raw=norm(original)
    hits=[]
    similar=[]
    for row in db.execute("""SELECT i.*,p.reported_paid_cents,r.reimbursed_at
                           FROM case_index i JOIN (SELECT id registered_id FROM cases) c ON c.registered_id=i.task LEFT JOIN purchases p ON p.id=i.task
                           LEFT JOIN reimbursements r ON r.id=i.task WHERE """+" AND ".join(conditions),values):
        dates=json.loads(row["dates"])
        dated=bool(request.start_date or request.end_date)
        if dated and dates and not any((not request.start_date or d>=request.start_date) and
                                      (not request.end_date or d<=request.end_date) for d in dates):
            continue
        fields=[norm(x) for x in row["product"].split() if x]
        exact=mentions_id(row["sku"],original) or mentions_id(request.order_ref,original)
        common=grams(raw)&grams(norm(row["title"]))
        matches=matches_fields(term,fields)
        item=dict(id=row["task"],rev=row["rev"],title=row["title"],sku=row["sku"],
                  category=row["category"],status=row["status"],docs=row["doc_count"],
                  reported_paid_cents=row["reported_paid_cents"],paid_cents=row["paid"],dates=dates[-3:],kinds=json.loads(row["kinds"]))
        # Keep already-invoiced cases visible. Never manufacture a unique match by
        # silently excluding a conflicting case based on inferred missing documents.
        missing=request.missing_document and request.missing_document not in item["kinds"]
        trusted=bool(exact or (common and row["purchased"] and matches and
                          (len(term)>=2 and term in raw)))
        # A speculative filter can turn multiple plausible orders into a false singleton.
        if (request.sku and not mentions_id(request.sku,original)
                or request.order_ref and not mentions_id(request.order_ref,original)
                or any(c.isdigit() for c in term) and not mentions_id(request.query,original)
                or (dated or request.paid_cents is not None) and not exact):
            trusted=False
        if (dated and not dates) or (request.intent=="resume" and (row["reimbursed_at"] or row["status"]=="可导出" or not missing and request.missing_document)):
            trusted=False
        if not term and not (request.sku or request.order_ref or request.paid_cents or dated):
            trusted=False
        if exact or matches or not term or request.sku or request.order_ref:
            hits.append((int(exact)*100+len(common)+int(bool(missing)),trusted,item))
        else:
            similar.append((row["product"],item))
    if not hits and similar:
        cache=os.getenv("LAB_MODEL_CACHE")
        try:
            for text,item in similar:
                score=len(grams(term)&grams(norm(text)))/max(1,len(grams(term)))
                if cache:
                    score=max(score,float(vector(cache,request.query) @ vector(cache,text)))
                if score>=0.65:
                    hits.append((score,False,item))
        except (ImportError,OSError,RuntimeError,ValueError,StopIteration):
            pass
    def day(hit):
        dates = hit[2]["dates"]
        return dates[0] if len(dates) == 1 else ""

    # Never use insertion order as purchase chronology or assume an undated
    # candidate is older. A time preference can only resolve a read.
    hits.sort(key=lambda h: (day(h) if request.latest else "", h[0], day(h)), reverse=True)
    unique = len(hits) == 1 and hits[0][1]
    recent = (request.latest and len(hits) > 1 and all(day(h) for h in hits)
              and hits[0][1] and day(hits[0]) > day(hits[1]))
    return {"items": [i for _, _, i in hits[:8]], "total": len(hits),
            "can_resume": bool(unique and request.intent == "resume"),
            "can_inspect": bool(unique or recent), "intent": request.intent}


def match_attachment(db, documents):
    """Suggest a receipt target locally. Price alone is never authority to write."""
    if len(documents) != 1:
        return None
    doc = documents[0]
    if doc["kind"] != "发票":
        return None
    ref = (doc.get("ref") or "").strip()
    cents = doc.get("cents")
    if not ref and (not cents or cents <= 0):
        return None
    # Include the current record in the ambiguity check.
    query = SearchCases(intent="resume", order_ref=ref, paid_cents=None if ref else cents,
                        missing_document="发票")
    result = ranked(db, 0, query, ref)
    if not result["items"]:
        return None
    item = result["items"][0]
    known = {v for v in (item.get("paid_cents"), item.get("reported_paid_cents")) if v}
    if not ref or not cents or known != {cents} or not result["can_resume"]:
        result["can_resume"] = False
        return result
    refs = db.execute("SELECT refs FROM case_index WHERE task=?", (item["id"],)).fetchone()
    if set(json.loads(refs["refs"])) != {ref.casefold()}:
        result["can_resume"] = False
    existing = db.execute("""SELECT e.parsed FROM evidence e JOIN links l ON e.id=l.evidence
                             WHERE l.task=?""", (item["id"],))
    merchants = {norm(json.loads(x["parsed"]).get("merchant") or "") for x in existing} - {""}
    if merchants and doc.get("merchant") and merchants != {norm(doc["merchant"])}:
        result["can_resume"] = False
    return result
