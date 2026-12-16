"""A case only exists after registration. tasks are versioned execution cursors."""
import json
import os
import sqlite3
import tempfile
from pathlib import Path

from ..domain import digest, require
from .sessions import encode, transaction

SCHEMA = [
"""CREATE TABLE cases(
 id INTEGER PRIMARY KEY REFERENCES tasks(id), title TEXT NOT NULL, category TEXT NOT NULL,
 purchase TEXT, reported_amount INTEGER, business_date TEXT, order_records TEXT NOT NULL DEFAULT '[]',
 payment_records TEXT NOT NULL DEFAULT '[]', invoices TEXT NOT NULL DEFAULT '[]',
 status TEXT NOT NULL DEFAULT '待补充', reimbursed_at TEXT, verified_cents INTEGER,
 version INTEGER NOT NULL DEFAULT 1, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
 updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
"""CREATE TABLE confirmations(
 id TEXT PRIMARY KEY, session_id INTEGER NOT NULL, task INTEGER NOT NULL, action TEXT NOT NULL,
 payload TEXT NOT NULL, snapshot_hash TEXT NOT NULL, focus_version INTEGER NOT NULL,
 revision INTEGER NOT NULL, operation_id TEXT UNIQUE, decision INTEGER, result TEXT,
 expires INTEGER NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""",
"""CREATE INDEX pending_confirmations ON confirmations(session_id,task,revision)""",
"""CREATE TABLE agent_checkpoints(
 session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
 agent_type TEXT NOT NULL, task INTEGER NOT NULL, state_json TEXT NOT NULL,
 revision INTEGER NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(session_id,agent_type))""",
"""ALTER TABLE sessions ADD COLUMN active_agent TEXT NOT NULL DEFAULT '采购'""",
"""CREATE TABLE file_store(id INTEGER PRIMARY KEY, sha TEXT NOT NULL UNIQUE,
 name TEXT, raw BLOB, parsed TEXT, source TEXT, owner INTEGER, path TEXT,
 CHECK(raw IS NOT NULL OR path IS NOT NULL))""",
]
COMPATIBILITY = [
# Compatibility views keep existing read-only tools and evaluation queries working.
"""CREATE VIEW purchases AS SELECT id,json_extract(purchase,'$.sku') sku_id,
 title product_name,json_extract(purchase,'$.spec') spec,
 json_extract(purchase,'$.reference_cents') reference_cents,
 json_extract(purchase,'$.quantity') quantity,reported_amount reported_paid_cents,
 business_date purchase_date,json_extract(purchase,'$.order_no') order_no,created_at
 FROM cases WHERE purchase IS NOT NULL""",
"""CREATE VIEW reimbursements AS SELECT id,CASE WHEN purchase IS NOT NULL THEN id END purchase_id,
 category,status,verified_cents,reimbursed_at,created_at FROM cases""",
"""CREATE VIEW links AS SELECT owner task,id evidence FROM file_store WHERE owner IS NOT NULL""",
"""CREATE VIEW evidence AS SELECT id,sha,name,coalesce(raw,read_original(path)) raw,parsed,
 owner reimbursement_id,source FROM file_store""",
"""CREATE TRIGGER file_edit INSTEAD OF UPDATE OF parsed ON evidence BEGIN
 UPDATE file_store SET parsed=NEW.parsed WHERE id=OLD.id; END""",
"""CREATE TRIGGER file_replace INSTEAD OF UPDATE OF raw ON evidence BEGIN
 UPDATE file_store SET raw=NEW.raw WHERE id=OLD.id; END""",
"""CREATE TRIGGER invalidate_receipt AFTER UPDATE OF parsed ON file_store WHEN OLD.parsed!=NEW.parsed BEGIN
 DELETE FROM case_assessments WHERE case_id IN (SELECT owner FROM file_store
 WHERE id=NEW.id OR lower(json_extract(parsed,'$.number')) IN
 (lower(nullif(json_extract(OLD.parsed,'$.number'),'')),lower(nullif(json_extract(NEW.parsed,'$.number'),'')))); END""",
"""CREATE TRIGGER invalidate_summary AFTER DELETE ON case_assessments BEGIN
 UPDATE cases SET verified_cents=NULL,status=CASE WHEN reimbursed_at IS NOT NULL THEN '已完成'
 ELSE '待核验' END WHERE id=OLD.case_id; END"""
]


def installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cases'").fetchone()


def backup(db, root):
    # Backup the SQLite snapshot including WAL before making any schema changes.
    if installed(db) or not db.execute("SELECT 1 FROM sqlite_master WHERE name='tasks'").fetchone():
        return
    folder = root / 'backups'
    folder.mkdir(mode=0o700,exist_ok=True)
    fd,name=tempfile.mkstemp(prefix="before-cases-",suffix=".sqlite3",dir=folder)
    os.close(fd)
    dest=sqlite3.connect(name)
    try:
        db.backup(dest)
        require(dest.execute("PRAGMA integrity_check").fetchone()[0]=="ok","备份校验失败")
    finally:
        dest.close()


def initialize(db,root):
    from . import sessions
    with transaction(db):
        if installed(db):
            return
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        old=({r["id"]:dict(r) for r in db.execute("SELECT * FROM reimbursements")}
             if "reimbursements" in tables else {})
        purchased={}
        for row in (db.execute("SELECT * FROM purchases") if "purchases" in tables else []):
            record=dict(row)
            key=record.pop("id")
            created=record.pop("created_at")
            record["sku"]=record.pop("sku_id")
            record["title"]=record.pop("product_name")
            purchased[key]=dict(created=created,product=record)
        for name in ("ledger_attach","ledger_detach","ledger_invalidate","invalidate_edited_receipt"):
            db.execute("DROP TRIGGER IF EXISTS "+name)
        # Unscoped pre-upgrade observations are not reusable by the model.
        db.execute("ALTER TABLE observations ADD COLUMN session_id INTEGER")
        db.execute("ALTER TABLE observations ADD COLUMN agent_type TEXT")
        for stmt in SCHEMA:
            db.execute(stmt)
        columns={c["name"] for c in db.execute("PRAGMA table_info(evidence)")}
        source="e.source" if "source" in columns else "'未知'"
        owner="coalesce(e.reimbursement_id,l.task)" if "reimbursement_id" in columns else "l.task"
        db.execute(f"""INSERT INTO file_store(id,sha,name,raw,parsed,source,owner)
                    SELECT e.id,e.sha,e.name,e.raw,e.parsed,{source},{owner}
                    FROM evidence e LEFT JOIN links l ON e.id=l.evidence""")
        for name in ("links","evidence","reimbursements","purchases"):
            db.execute("DROP TABLE IF EXISTS "+name)
        for stmt in COMPATIBILITY:
            db.execute(stmt)
        for row in list(db.execute("SELECT * FROM tasks")):
            task=row["id"]
            state=json.loads(row["state"])
            state.pop("delegated",None)
            if task in purchased and not state.get("reported_purchase"):
                state["reported_purchase"]=purchased[task]["product"]
            state.setdefault("docs",[])
            state.setdefault("agent","采购")
            state["docs"]=list(dict.fromkeys(state["docs"]+[r[0] for r in db.execute(
                "SELECT id FROM file_store WHERE owner=? ORDER BY id",(task,))]))
            if task in old or task in purchased or state["docs"] or state.get("reported_purchase"):
                state.setdefault("category",old.get(task,{}).get("category","设备耗材"))
                state["registered"]=True
                write_case(db,root,task,state)
                db.execute("""UPDATE cases SET reimbursed_at=?,created_at=coalesce(?,created_at)
                              WHERE id=?""",(old.get(task,{}).get("reimbursed_at"),
                              purchased.get(task,{}).get("created") or old.get(task,{}).get("created_at"),task))
                refresh_amount(db,task)
            for link in list(db.execute("SELECT * FROM session_cases WHERE case_id=?",(task,))):
                memory=json.loads(link["context"]) if link["seen_rev"]==row["rev"] else {}
                memory.pop("delegated",None)
                sessions.persist_roles(db,link["session_id"],task,row["rev"],{**state,**memory})
            db.execute("UPDATE tasks SET state=? WHERE id=?",(encode(sessions.cursor_state(state)),task))
        require(not db.execute("PRAGMA foreign_key_check").fetchone(),"迁移后关联校验失败")
        require(not db.execute("SELECT 1 FROM file_store WHERE owner IS NOT NULL AND path IS NULL").fetchone(),
                "迁移发现凭证归属异常，请核对备份")


def group(kind):
    if kind in ("发票","交通票","住宿票"):
        return "invoices"
    if kind in ("支付","充值"):
        return "payment_records"
    return "order_records"


def materialize(root,task,row,kind):
    folder=Path("files")/str(task)/group(kind)
    rel=folder/(str(row["id"])+"-"+(row["sha"][:24] if len(row["sha"])==64 else "legacy")+Path(row["name"]).suffix[:10])
    path=root/rel
    require(not any(p.is_symlink() for p in (path,*path.parents) if root in p.parents),"凭证路径不允许符号链接")
    raw=row["raw"]
    if row["path"]==str(rel) and raw is None:
        return str(rel)
    if raw is None:
        raw=(root/row["path"]).read_bytes()
    if len(row["sha"])==64:
        require(digest(raw)==row["sha"],"凭证哈希不匹配，已中止")
    path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    if path.exists():
        require(path.read_bytes()==raw,"原件冲突，已停止写入")
    else:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as tmp:
            tmp.write(raw)
        os.replace(tmp.name,path)
    return str(rel)


def write_case(db,root,task,state):
    product=state.get("reported_purchase")
    if not state.get("registered"):
        return
    prior=db.execute("SELECT * FROM cases WHERE id=?",(task,)).fetchone()
    if prior and prior["purchase"]:
        require(product and json.loads(prior["purchase"])["sku"]==product["sku"],"请另建事项",409)
    groups={"order_records":[],"payment_records":[],"invoices":[]}
    for key in state["docs"]:
        row=db.execute("SELECT * FROM file_store WHERE id=?",(key,)).fetchone()
        require(row and row["owner"] in (None,task),"同一文件已用于其他事项，请核对后再处理",409)
        parsed=json.loads(row["parsed"])
        path=materialize(root,task,row,parsed["kind"])
        if row["owner"]!=task or row["path"]!=path:
            db.execute("UPDATE file_store SET owner=?,path=?,raw=NULL WHERE id=?",(task,path,key))
        groups[group(parsed["kind"])].append(dict(parsed,id=key,position=state["docs"].index(key),file=path,sha=row["sha"],source=row["source"]))
    product=product or {}
    values=dict(title=product.get("title") or state.get("case_title") or state.get("label") or state["category"]+"报销",
                category=state["category"],purchase=encode(product) if product else None,
                reported_amount=product.get("reported_paid_cents"),business_date=product.get("purchase_date"),
                **{k:encode(v) for k,v in groups.items()})
    if not prior:
        db.execute(f"INSERT INTO cases(id,{','.join(values)}) VALUES(?,{','.join('?' for _ in values)})",
                   (task,*values.values()))
    elif any(prior[k]!=v for k,v in values.items()):
        db.execute("UPDATE cases SET "+",".join(k+"=?" for k in values)+
                   ",version=version+1,updated_at=CURRENT_TIMESTAMP WHERE id=?",(*values.values(),task))


def refresh_amount(db,task):
    db.execute("""UPDATE cases SET verified_cents=(SELECT paid_cents FROM case_assessments WHERE case_id=? AND issues='[]'),
        status=CASE WHEN reimbursed_at IS NOT NULL THEN '已完成'
        WHEN NOT EXISTS(SELECT 1 FROM case_assessments WHERE case_id=?) THEN
           CASE WHEN invoices='[]' OR payment_records='[]' OR order_records='[]' THEN '待补充' ELSE '待核验' END
        WHEN EXISTS(SELECT 1 FROM case_assessments WHERE case_id=? AND issues='[]') THEN '材料齐全'
        WHEN EXISTS(SELECT 1 FROM case_assessments WHERE case_id=? AND missing_documents!='[]') THEN '待补充'
        ELSE '待核验' END WHERE id=?""",(task,)*5)


def records(db,task):
    def one(view):
        row=db.execute("SELECT * FROM "+view+" WHERE id=?",(task,)).fetchone()
        return dict(row) if row else None
    return dict(purchase=one("purchases"),reimbursement=one("reimbursements"))
