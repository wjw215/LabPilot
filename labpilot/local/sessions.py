"""Conversation timelines and per-case conversational memory, separate from business facts."""
import json
from contextlib import contextmanager

from ..domain import require


ROLE_MEMORY = frozenset({"history", "summary", "recent_refs", "last_lookup", "history_choices"})
SHOP = {"display","selected","query","product_search"}
ROLE_MEMORY = ROLE_MEMORY | {"policy","policy_query","policy_source","policy_signature"}
MEMORY = ROLE_MEMORY | SHOP | {"role_memory","handoff_context","pending_confirmation"}


def activate_role(state, role):
    """Only the active role's memory is visible to existing context/summary code."""
    previous = state["agent"]
    if previous and previous != role:
        saved = state.setdefault("role_memory", {})
        saved[previous] = {key: state.pop(key) for key in ROLE_MEMORY if key in state}
        state.update(saved.pop(role, {}))
        state.setdefault("history", [])
        state.setdefault("policy",[])
    state["agent"] = role


def clear_memory(state):
    # Corrections invalidate conclusions in both roles, including the inactive role.
    for key in ROLE_MEMORY | {"role_memory"}:
        state.pop(key, None)
    state["history"] = []
    state["policy"] = []


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def split(state):
    return ({k:v for k,v in state.items() if k not in MEMORY},
            {k:v for k,v in state.items() if k in MEMORY})


@contextmanager
def transaction(db):
    if db.in_transaction:
        yield
    else:
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield


def initialize(db):
    _migrate_chats(db)
    # A separate monotonic id sequence keeps a deleted tab from targeting a new chat.
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='session_meta'").fetchone():
        return
    with transaction(db):
        db.execute("""CREATE TABLE IF NOT EXISTS session_meta(
            id INTEGER PRIMARY KEY AUTOINCREMENT, pinned INTEGER NOT NULL DEFAULT 0,
            revision INTEGER NOT NULL DEFAULT 0)""")
        db.execute("INSERT OR IGNORE INTO session_meta(id) SELECT id FROM sessions")
        # Keep metadata in sync during upgrades if an older client inserts a session.
        db.execute("""CREATE TRIGGER IF NOT EXISTS session_created AFTER INSERT ON sessions
            BEGIN INSERT OR IGNORE INTO session_meta(id) VALUES(NEW.id); END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS session_message AFTER INSERT ON dialogue
            BEGIN UPDATE session_meta SET revision=revision+1 WHERE id=NEW.session_id; END""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS session_changed AFTER UPDATE ON sessions
            BEGIN UPDATE session_meta SET revision=revision+1 WHERE id=NEW.id; END""")


def _migrate_chats(db):
    def installed():
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone()
    if installed():
        return
    with transaction(db):
        if installed():
            return
        db.execute("""CREATE TABLE sessions(
            id INTEGER PRIMARY KEY, active_case_id INTEGER NOT NULL REFERENCES tasks(id),
            version INTEGER NOT NULL DEFAULT 0, title TEXT NOT NULL DEFAULT '')""")
        db.execute("""CREATE TABLE session_cases(
            session_id INTEGER NOT NULL REFERENCES sessions(id), case_id INTEGER NOT NULL REFERENCES tasks(id),
            last_focus INTEGER NOT NULL, seen_rev INTEGER NOT NULL, context TEXT NOT NULL,
            PRIMARY KEY(session_id,case_id))""")
        db.execute("ALTER TABLE dialogue ADD COLUMN session_id INTEGER REFERENCES sessions(id)")
        db.execute("CREATE INDEX dialogue_by_session ON dialogue(session_id,id)")
        db.execute("CREATE INDEX active_by_case ON sessions(active_case_id)")
        # Preserve old deep links. Future sessions and cases allocate IDs independently.
        for row in db.execute("SELECT id,rev,state FROM tasks"):
            key = row["id"]
            facts,memory = split(json.loads(row["state"]))
            if facts.get("pending"):
                facts["pending_session"] = key
            title = (facts.get("reported_purchase") or {}).get("title") or facts.get("query") or facts.get("label","")
            db.execute("INSERT INTO sessions(id,active_case_id,title) VALUES(?,?,?)",(key,key,title[:70]))
            db.execute("INSERT INTO session_cases VALUES(?,?,0,?,?)",(key,key,row["rev"],encode(memory)))
            db.execute("UPDATE tasks SET state=? WHERE id=?", (encode(facts),key))
        db.execute("UPDATE dialogue SET session_id=task")


def new_case(db):
    state = dict(agent="", docs=[], selected=None, display=None, policy=[], status="就绪", pending="")
    return db.execute("INSERT INTO tasks(state) VALUES(?)",(encode(state),)).lastrowid


def open_session(db, task=None, session_id=None):
    """Return (session, active case, focus version). task is the legacy case-based entry."""
    if session_id is not None:
        row = db.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        require(row, "对话不存在", 404)
        require(task is None or task == row["active_case_id"], "当前事项已切换，请刷新",409)
    elif task is None:
        row = db.execute("SELECT * FROM sessions ORDER BY id DESC LIMIT 1").fetchone()
    else:
        row = db.execute("SELECT * FROM sessions WHERE active_case_id=? ORDER BY id LIMIT 1",(task,)).fetchone()
    if row:
        return row["id"], row["active_case_id"], row["version"]
    with transaction(db):
        task = task or new_case(db)
        target = db.execute("SELECT rev FROM tasks WHERE id=?", (task,)).fetchone()
        require(target, "事项不存在",404)
        sid = db.execute("INSERT INTO session_meta DEFAULT VALUES").lastrowid
        db.execute("INSERT INTO sessions(id,active_case_id) VALUES(?,?)",(sid,task))
        db.execute("INSERT INTO session_cases VALUES(?,?,0,?,'{}')",(sid,task,target["rev"]))
    return sid,task,0


def guard(db,sid,case,version):
    require(db.execute("SELECT 1 FROM sessions WHERE id=? AND active_case_id=? AND version=?",
                       (sid,case,version)).fetchone(), "对话已在其他窗口切换，请刷新后重试",409)


def focus(db,sid,case,version,rev,target,target_rev=None):
    with transaction(db):
        guard(db,sid,case,version)
        require(db.execute("SELECT 1 FROM tasks WHERE id=? AND rev=?",(case,rev)).fetchone(),
                "当前事项已更新，请刷新",409)
        if target == 0:
            target = new_case(db)
        row = db.execute("SELECT rev,state FROM tasks WHERE id=?", (target,)).fetchone()
        require(row and (target_rev is None or row["rev"]==target_rev), "目标事项已变化，请重新确认",409)
        state=json.loads(row["state"])
        require(not state.get("pending") or state.get("pending_session")==sid,
                "目标事项在其他对话中尚未完成，请先在那里处理",409)
        db.execute("""INSERT INTO session_cases VALUES(?,?,?,?,'{}')
                      ON CONFLICT(session_id,case_id) DO UPDATE SET last_focus=excluded.last_focus""",
                   (sid,target,version+1,row["rev"]))
        db.execute("UPDATE sessions SET active_case_id=?,active_agent=?,version=version+1 WHERE id=?",
                   (target,state.get("agent") or "采购",sid))
    return target,version+1


def cursor_state(state):
    # A task is a technical cursor, not a registered expense.
    data,_ = split(state)
    data.pop("delegated",None)
    data.pop("reported_purchase",None)
    if data.get("registered"):
        data.pop("docs",None)
    return data


def persist_roles(db,sid,task,rev,state):
    active=state["agent"] or "采购"
    current=db.execute("SELECT active_case_id FROM sessions WHERE id=?",(sid,)).fetchone()[0]==task
    if current:
        db.execute("UPDATE sessions SET active_agent=? WHERE id=? AND active_agent!=?",(active,sid,active))
    memory={k:state[k] for k in ROLE_MEMORY if k in state}
    if active=="采购":
        memory.update({k:state[k] for k in SHOP if k in state})
    if state.get("handoff_context"):
        memory["handoff_context"]=state["handoff_context"]
    if active=="报销":
        memory["active_case_id"]=task if state.get("registered") else None
        memory["pending_attachments"]=state.get("docs",[]) if not state.get("registered") else []
    if state.get("pending_confirmation"):
        memory["pending_confirmation"]=state["pending_confirmation"]
    roles={**state.get("role_memory",{}),active:memory}
    shop={k:state[k] for k in SHOP if k in state}
    if shop.get("display") or shop.get("selected") or shop.get("query"):
        roles.setdefault("采购",{}).update(shop)
    # Keep dormant threads resumable without leaking their history into another session.
    db.execute("UPDATE session_cases SET context=?,seen_rev=? WHERE session_id=? AND case_id=?",
               (encode(dict(roles=roles,active=active)),rev,sid,task))
    if current:
        for role,body in roles.items():
            # An empty, transient role during a lookup must not replace its prior task.
            if role!=active:
                prior=db.execute("SELECT task FROM agent_checkpoints WHERE session_id=? AND agent_type=?",
                                 (sid,role)).fetchone()
                if not body or (prior and prior[0]!=task):
                    continue
            db.execute("""INSERT INTO agent_checkpoints(session_id,agent_type,task,state_json,revision)
              VALUES(?,?,?,?,?) ON CONFLICT(session_id,agent_type) DO UPDATE SET
              task=excluded.task,state_json=excluded.state_json,revision=excluded.revision,updated_at=CURRENT_TIMESTAMP""",
              (sid,role,task,encode(body),rev))


def hydrate(db,sid,case,rev,state):
    state.setdefault("history",[])
    state.setdefault("policy",[])
    state.setdefault("display",None)
    state.setdefault("selected",None)
    state.setdefault("docs",[])
    record=db.execute("SELECT * FROM cases WHERE id=?",(case,)).fetchone()
    if record:
        state.update(registered=True,case_title=record["title"],category=record["category"])
        if record["purchase"]:
            state["reported_purchase"]=json.loads(record["purchase"])
        parts=[d for field in ("order_records","payment_records","invoices") for d in json.loads(record[field])]
        state["docs"]=[d["id"] for d in sorted(parts,key=lambda d:d.get("position",d["id"]))]
    if sid is None:
        return state
    row=db.execute("SELECT context,seen_rev FROM session_cases WHERE session_id=? AND case_id=?",
                   (sid,case)).fetchone()
    if row and row["seen_rev"]==rev:
        ctx=json.loads(row["context"])
        active=ctx.get("active",state.get("agent") or "采购")
        roles=ctx.get("roles",{})
        for cp in db.execute("SELECT * FROM agent_checkpoints WHERE session_id=? AND task=? AND revision=?",
                             (sid,case,rev)):
            roles[cp["agent_type"]]=json.loads(cp["state_json"])
        if roles:
            if state.get("agent"):
                state["agent"]=active
            for key in SHOP:
                if key in roles.get("采购",{}):
                    state[key]=roles["采购"][key]
            body=roles.pop(active,{})
            state.update({k:v for k,v in body.items() if k in MEMORY})
            if roles:
                state["role_memory"]={role:{k:v for k,v in values.items() if k in ROLE_MEMORY}
                                   for role,values in roles.items()}
    return state


def save_memory(db,sid,case,rev,state):
    persist_roles(db,sid,case,rev,state)
    title=state.get("label") or state.get("query")
    if title:
        db.execute("UPDATE sessions SET title=? WHERE id=? AND title=''",(title[:48],sid))


def related(db,sid):
    rows=db.execute("""SELECT t.id,t.rev,t.state,p.order_no FROM session_cases sc JOIN tasks t ON sc.case_id=t.id
                       LEFT JOIN purchases p ON p.id=t.id
                       WHERE sc.session_id=? ORDER BY sc.last_focus DESC""",(sid,))
    items=[]
    for row in rows:
        s=hydrate(db,sid,row["id"],row["rev"],json.loads(row["state"]))
        product=s.get("reported_purchase") or {}
        title=product.get("title") or s.get("query") or s.get("label") or "新事项"
        topic=product.get("title") or s.get("query") or s.get("category") or "其他事项"
        blank=not (s.get("label") or product or s["docs"] or s.get("display"))
        items.append(dict(id=row["id"],rev=row["rev"],title=title[:70],agent=s["agent"],
                          topic=topic[:55],sku=product.get("sku"),order_no=row["order_no"],blank=blank,pending=bool(s.get("pending")),
                          has_list=bool(s.get("display")),purchased=bool(product)))
    return items


def sidebar(db):
    return [dict(r) for r in db.execute("""SELECT s.id, s.active_case_id,m.pinned,m.revision,
        coalesce(nullif(s.title,''),i.title,'新对话') title, coalesce(i.category,'') category,
        i.sku, i.doc_count docs, p.order_no, r.status progress,
        json_extract(t.state,'$.pending_session')=s.id pending,
        (SELECT count(*) FROM session_cases WHERE session_id=s.id) case_count
        FROM sessions s JOIN session_meta m ON m.id=s.id JOIN tasks t ON t.id=s.active_case_id
        LEFT JOIN case_index i ON i.task=s.active_case_id
        LEFT JOIN purchases p ON p.id=s.active_case_id LEFT JOIN reimbursements r ON r.id=s.active_case_id
        ORDER BY m.pinned DESC,s.id DESC""")]

def manage(db,sid,revision,*,title=None,pinned=None,delete=False):
    """Only remove the timeline and its private memory. Preserve the case ledger."""
    with transaction(db):
        row=db.execute("SELECT revision FROM session_meta WHERE id=?",(sid,)).fetchone()
        require(row,"找不到这段对话，请刷新",404)
        require(row["revision"]==revision,"对话已更新，请刷新后再操作",409)
        if delete:
            # Release interrupted turns so that another conversation can resume this case.
            db.execute("""UPDATE tasks SET state=json_set(json_remove(state,'$.pending_session'),'$.pending',''),
                          rev=rev+1 WHERE id IN (SELECT case_id FROM session_cases WHERE session_id=?)
                          AND json_extract(state,'$.pending_session')=?""",(sid,sid))
            db.execute("DELETE FROM confirmations WHERE session_id=? AND decision IS NULL",(sid,))
            db.execute("DELETE FROM observations WHERE session_id=?",(sid,))
            db.execute("DELETE FROM dialogue WHERE session_id=?",(sid,))
            db.execute("DELETE FROM session_cases WHERE session_id=?",(sid,))
            db.execute("DELETE FROM sessions WHERE id=?",(sid,))
            db.execute("DELETE FROM session_meta WHERE id=?",(sid,))
        else:
            require(title is not None or pinned is not None,"请选择操作")
            if title is not None:
                title=" ".join(title.split())
                require(0<len(title)<=70,"标题请输入 1 至 70 个字符")
                db.execute("UPDATE sessions SET title=? WHERE id=?",(title,sid))
            if pinned is not None:
                db.execute("UPDATE session_meta SET pinned=?,revision=revision+1 WHERE id=?",(int(pinned),sid))
        return sidebar(db)


def workbench(db, policy_dir=None):
    """Read cases only, with no side effects on sessions or focus."""
    from .assessments import policy_versions
    version=policy_versions(policy_dir) if policy_dir else None
    board={"active":[],"completed":[]}
    rows=db.execute("""SELECT c.*,a.policy_version,a.missing_documents,a.issues,
        json_extract(t.state,'$.policy_as_of') policy_as_of,
        json_extract(t.state,'$.policy_pinned') policy_pinned
        FROM cases c JOIN tasks t ON t.id=c.id
        LEFT JOIN case_assessments a ON a.case_id=c.id ORDER BY c.updated_at DESC,c.id DESC""")
    for row in rows:
        counts={label:len(json.loads(row[field])) for label,field in
                (("订单","order_records"),("支付","payment_records"),("发票","invoices"))}
        missing=json.loads(row["missing_documents"] or "[]")
        status=row["status"]
        stale=bool(version and row["policy_version"] and version(dict(row))!=row["policy_version"])
        if row["reimbursed_at"]:
            detail="已确认到账"+(" · "+"、".join(missing) if missing else "")
        elif stale:
            status,detail="待核验","核验快照已过期，请重新核验"
        else:
            issues=missing or json.loads(row["issues"] or "[]")
            detail="、".join(issues) or ("材料已齐，等待到账" if status=="材料齐全" else
                  "待补充"+"、".join(k for k,v in counts.items() if not v) if status=="待补充" else "请重新核验")
        # A receipt can be settled offline even if its documents were never verified.
        needed=[]
        if status=="待补充" and not row["reimbursed_at"]:
            needed=[m.removeprefix("缺少").removeprefix("请补充").removeprefix("请提供").removeprefix("请补录").removesuffix("凭证")
                    for m in missing]
            if not needed and row["category"]=="设备耗材":
                needed=[k for k,v in counts.items() if not v]
        board["completed" if row["reimbursed_at"] else "active"].append(dict(
            id=row["id"],category=row["category"],purchased=row["purchase"] is not None,
            verified=not stale and row["verified_cents"] is not None,missing=needed,stale=stale,
            title=row["title"][:70],status=status,detail=detail[:120],counts=counts,
            amount=row["verified_cents"] or row["reported_amount"],updated=row["updated_at"]))
    return board
