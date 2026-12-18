"""Single-user checkpoints. File access requires a user-selected upload or an explicit local grant."""
import json
import os
import fcntl
import sqlite3
from . import tracing, experience
import stat
from pathlib import Path

from ..domain import LIMIT, digest, require
from . import ledger, sessions
from .expenses import parse
from .history import initialize, index_case
from ..parsing import extract


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def read_granted(path: Path):
    require(not any(p.is_symlink() for p in (path, *path.parents)), "不读取符号链接")
    require(path.is_file(), "请选择普通文件")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        require(stat.S_ISREG(os.fstat(f.fileno()).st_mode), "不支持特殊文件")
        raw = f.read(LIMIT + 1)
    require(0 < len(raw) <= LIMIT, "文件为空或超过 8 MB")
    return raw


class Store:
    def __init__(self, root: Path, *, interactive=True):
        self.root = root
        self.write_guard = None
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(root / "local.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.interactive=interactive
        self.db.execute("PRAGMA foreign_keys=ON")
        def original(name):
            if not name:
                return None
            path=(root/name).resolve()
            require(path.is_relative_to((root/"files").resolve()),"原件路径无效")
            return path.read_bytes()
        self.db.create_function("read_original",1,original)
        if not ledger.installed(self.db):
            # Serialize first use across ASGI workers, including the pre-migration snapshot.
            with (root/".migration.lock").open("a") as lock:
                fcntl.flock(lock,fcntl.LOCK_EX)
                if not ledger.installed(self.db):
                    ledger.backup(self.db,root)
                    self.bootstrap()
        experience.initialize(self.db)
        if not self.db.execute("SELECT 1 FROM sqlite_master WHERE name='case_index'").fetchone():
            initialize(self.db)

    def bootstrap(self):
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS observations(
            id INTEGER PRIMARY KEY,task INTEGER,tool TEXT,body TEXT,stamp TEXT);
        CREATE TABLE IF NOT EXISTS prefs(id INTEGER PRIMARY KEY, text TEXT UNIQUE);
        CREATE TABLE IF NOT EXISTS dialogue(id INTEGER PRIMARY KEY, task INTEGER, body TEXT);
        CREATE TABLE IF NOT EXISTS synced(scope TEXT,mid BLOB,PRIMARY KEY(scope,mid));
        CREATE TABLE IF NOT EXISTS tasks (
            id INTEGER PRIMARY KEY, rev INTEGER DEFAULT 0, state TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS evidence (
            id INTEGER PRIMARY KEY, sha TEXT UNIQUE, name TEXT, raw BLOB, parsed TEXT);
        CREATE TABLE IF NOT EXISTS links (
            evidence INTEGER PRIMARY KEY, task INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS case_packages(
            task INTEGER PRIMARY KEY REFERENCES tasks(id), fingerprint TEXT NOT NULL,
            folder TEXT NOT NULL, checksum TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS case_assessments (
            case_id INTEGER PRIMARY KEY, evidence_revision INTEGER NOT NULL,
            policy_version TEXT NOT NULL, missing_documents TEXT NOT NULL, issues TEXT NOT NULL,
            paid_cents INTEGER, kinds TEXT NOT NULL, assessment_status TEXT NOT NULL,
            verified_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS displays (
            id INTEGER PRIMARY KEY, task INTEGER, payload TEXT);
        CREATE TABLE IF NOT EXISTS traces (
            task INTEGER, rev INTEGER, event TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP);
        """)
        initialize(self.db)
        sessions.initialize(self.db)
        ledger.initialize(self.db,self.root)

    def load(self, task=None, session_id=None):
        if task is None:
            row = self.db.execute("SELECT * FROM tasks ORDER BY id DESC LIMIT 1").fetchone()
        else:
            row = self.db.execute("SELECT * FROM tasks WHERE id=?", (task,)).fetchone()
        if row:
            return row["id"], row["rev"], sessions.hydrate(self.db,session_id,row["id"],row["rev"],json.loads(row["state"]))
        require(task in (None, 0), "事项不存在")
        sid,key,_ = sessions.open_session(self.db,0)
        return self.load(key,sid)

    def save(self, task, rev, state, events, on_save=None, mail_keys=(), assessing=False,
             *, session_id, focus_version):
        with sessions.transaction(self.db):
            if self.write_guard:
                self.write_guard()
            sessions.guard(self.db,session_id,task,focus_version)
            previous = self.load(task)[2]
            require(not previous.get("pending") or previous.get("pending_session")==session_id,
                    "另一对话正在处理这笔事项",409)
            if not self.interactive and (state.get("reported_purchase") or state["docs"]):
                state["registered"]=True
            for key in set(state["docs"])-set(previous["docs"]):
                require(self.db.execute("""SELECT 1 FROM file_store WHERE id=? AND (owner IS NULL OR owner=?)
                    AND NOT EXISTS(SELECT 1 FROM tasks t, json_each(t.state,'$.docs') j
                        WHERE t.id<>? AND j.value=? AND EXISTS
                        (SELECT 1 FROM session_cases sc WHERE sc.case_id=t.id))""",
                    (key,task,task,key)).fetchone(),"同一文件已用于其他事项，请核对后再处理",409)
            facts=sessions.cursor_state(state)
            if facts["pending"]:
                facts["pending_session"]=session_id
            else:
                facts.pop("pending_session",None)
            changed = self.db.execute(
                "UPDATE tasks SET rev=rev+1,state=? WHERE id=? AND rev=?",
                (dump(facts), task, rev)).rowcount
            require(changed, "事项已在其他窗口更新，请重新打开", 409)
            sessions.save_memory(self.db,session_id,task,rev+1,state)
            ledger.write_case(self.db,self.root,task,state)
            removed = set(previous["docs"]) - set(state["docs"])
            # Another case may gain or lose a duplicate invoice on association.
            for key in removed | (set(state["docs"]) - set(previous["docs"])):
                self.db.execute("""DELETE FROM case_assessments WHERE case_id IN (
                    SELECT l.task FROM links l JOIN evidence e ON e.id=l.evidence
                    WHERE lower(json_extract(e.parsed,'$.number'))=(
                        SELECT lower(nullif(json_extract(parsed,'$.number'),'')) FROM evidence WHERE id=?))""",
                    (key,))
            for key in removed:
                self.db.execute("UPDATE file_store SET owner=NULL WHERE owner=? AND id=?",(task,key))
            index_case(self.db,task,rev+1,state)
            if mail_keys:
                require(state["docs"], "邮件材料尚未关联")
                self.db.executemany("INSERT OR IGNORE INTO synced(scope,mid) VALUES(?,?)",mail_keys)
            if on_save:
                on_save(previous, rev+1, events)
            ledger.refresh_amount(self.db, task)
            self.db.executemany("INSERT INTO traces(task,rev,event) VALUES(?,?,?)",
                                [(task, rev+1, dump(e)) for e in events])
        return rev + 1

    def snapshot(self, task, products):
        with self.db:
            return self.db.execute("INSERT INTO displays(task,payload) VALUES(?,?)",
                                   (task, dump(products))).lastrowid

    def products(self, task, display):
        row = self.db.execute("SELECT payload FROM displays WHERE id=? AND task=?",
                              (display, task)).fetchone()
        return json.loads(row[0]) if row else []

    def attach(self, path):
        return self.attach_bytes(path.name, read_granted(path))

    @tracing.span("receipts.parse")
    def prepare_document(self, name, raw):
        """Parse once in memory. No evidence is saved before resolving the target."""
        name=Path(name).name
        require(len(name.encode())<=220 and name.isprintable(),"文件名过长或包含不可见字符，请重命名")
        require(0<len(raw)<=LIMIT and name,"文件为空或超过 8 MB")
        sha = digest(raw)
        row = self.db.execute("SELECT parsed FROM evidence WHERE sha=?", (sha,)).fetchone()
        if row:
            parsed = json.loads(row[0])
        else:
            pages, method = extract(name, raw)
            parsed = dict(parse(name, "\n".join(pages)), method=method)
        return name, raw, sha, parsed

    def attach_bytes(self, name, raw, source="本地上传"):
        return self.save_document(self.prepare_document(name, raw), source)

    def save_document(self, document, source):
        name, raw, sha, parsed = document
        with sessions.transaction(self.db):
            self.db.execute("INSERT OR IGNORE INTO file_store(sha,name,raw,parsed,source) VALUES(?,?,?,?,?)",
                            (sha, name, raw, dump(parsed), source))
            if parsed.get("method")=="视觉补识，请核对":
                self.db.execute("""UPDATE file_store SET parsed=? WHERE sha=? AND owner IS NULL
                    AND json_extract(parsed,'$.method')!='手动核对'""",(dump(parsed),sha))
            return self.db.execute("SELECT id FROM evidence WHERE sha=?", (sha,)).fetchone()[0]

    def documents(self, ids):
        docs = []
        for key in ids:
            row = self.db.execute("SELECT id,name,sha,parsed,source FROM evidence WHERE id=?", (key,)).fetchone()
            docs.append(dict(json.loads(row["parsed"]), id=key, name=row["name"], sha=row["sha"], source=row["source"]))
        return docs

    def displays(self,task=None):
        rows=self.db.execute("SELECT id,task,payload FROM displays WHERE task=? ORDER BY id DESC LIMIT 20",(task,)) if task else self.db.execute("SELECT id,task,payload FROM displays ORDER BY id DESC LIMIT 30")
        return [(r["id"],r["task"],json.loads(r["payload"])) for r in rows]

    def preference(self,text):
        require(0<len(text.strip())<=150,"偏好限 150 字")
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO prefs(text) VALUES(?)",(text.strip(),))

    def preferences(self):
        return [dict(x) for x in self.db.execute("SELECT * FROM prefs ORDER BY id DESC")]

    @tracing.span("state.archive")
    def archive(self,task,text,reply,cards,*,session_id):
        with self.db:
            self.db.execute("INSERT INTO dialogue(session_id,task,body) SELECT ?,?,? WHERE EXISTS(SELECT 1 FROM session_cases WHERE session_id=? AND case_id=?)",
                            (session_id,task,dump(dict(text=text,reply=reply,cards=cards)),session_id,task))

    def history(self,query="",exclude=None):
        out=[]
        for row in self.db.execute("""SELECT t.id,t.rev,t.state,p.order_no,r.status AS progress
                                    FROM tasks t LEFT JOIN purchases p ON p.id=t.id
                                    LEFT JOIN reimbursements r ON r.id=t.id
                                    WHERE r.id IS NOT NULL ORDER BY t.id DESC"""):
            s=self.load(row["id"])[2]
            if row["id"]==exclude:
                continue
            purchase=s.get("reported_purchase") or {}
            title=purchase.get("title") or s.get("case_title") or s.get("query") or s.get("label") or "新对话"
            category=s.get("category","设备耗材")
            if query and query.casefold() not in (title+category+purchase.get("sku","")+s.get("query","")+s.get("label","")).casefold():
                continue
            out.append(dict(id=row["id"],rev=row["rev"],title=title[:70],category=category,status=row["progress"],
                            docs=len(s["docs"]),sku=purchase.get("sku"),order_no=row["order_no"],progress=row["progress"]))
        return out

    def close(self):
        self.db.close()
