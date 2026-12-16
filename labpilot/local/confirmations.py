"""A model can propose an action. Only a user channel can commit it."""
import json
import time
from uuid import uuid4

from ..domain import digest, require
from . import sessions


def snapshot(rt,action,body):
    return digest(sessions.encode([rt.session_id,rt.id,rt.focus_version,rt.rev,action,body]).encode())


def propose(rt,action,body):
    db=rt.store.db
    with sessions.transaction(db):
        if rt.store.write_guard:
            rt.store.write_guard()
        sessions.guard(db,rt.session_id,rt.id,rt.focus_version)
        require(db.execute("SELECT 1 FROM tasks WHERE id=? AND rev=?",(rt.id,rt.rev)).fetchone(),
                "事项已变化，请重新确认",409)
        ident=uuid4().hex
        db.execute("DELETE FROM confirmations WHERE session_id=? AND task=? AND decision IS NULL",
                   (rt.session_id,rt.id))
        db.execute("""INSERT INTO confirmations(id,session_id,task,action,payload,snapshot_hash,
                    focus_version,revision,expires) VALUES(?,?,?,?,?,?,?,?,?)""",
                   (ident,rt.session_id,rt.id,action,sessions.encode(body),snapshot(rt,action,body),
                    rt.focus_version,rt.rev,int(time.time())+900))
        db.execute("""UPDATE agent_checkpoints SET state_json=json_set(state_json,'$.pending_confirmation',?)
                   WHERE session_id=? AND task=? AND agent_type=?""",
                   (ident,rt.session_id,rt.id,rt.state["agent"]))
    return ident


def pending(rt):
    row=rt.store.db.execute("""SELECT * FROM confirmations WHERE session_id=? AND task=?
        AND revision=? AND focus_version=? AND decision IS NULL AND expires>?""",
        (rt.session_id,rt.id,rt.rev,rt.focus_version,int(time.time()))).fetchone()
    if row:
        return dict(id=row["id"],action=row["action"],expires=row["expires"],**json.loads(row["payload"]))


def decide(rt,ident,operation_id,approve):
    db=rt.store.db
    with sessions.transaction(db):
        row=db.execute("SELECT * FROM confirmations WHERE id=? AND session_id=? AND task=?",
                       (ident,rt.session_id,rt.id)).fetchone()
        require(row,"确认单不存在",404)
        if row["decision"] is not None:
            require(row["operation_id"]==operation_id and row["decision"]==approve,
                    "确认单已处理，操作冲突",409)
            return json.loads(row["result"])
        require(not db.execute("SELECT 1 FROM confirmations WHERE operation_id=?",(operation_id,)).fetchone(),
                "操作编号已被其他请求使用",409)
        require(row["expires"]>time.time(),"确认单已过期",409)
        sessions.guard(db,rt.session_id,rt.id,rt.focus_version)
        action=row["action"]
        body=json.loads(row["payload"])
        require(row["snapshot_hash"]==snapshot(rt,action,body) and not rt.state["pending"],
                "对话或事项已变化，请重新确认",409)
        rt.state.pop("pending_confirmation",None)
        if approve:
            if action=="purchase":
                order=body["fields"].get("order_no")
                if order:
                    require(not db.execute("""SELECT 1 FROM purchases WHERE id<>? AND sku_id=?
                            AND order_no=? COLLATE NOCASE""",(rt.id,body["item"]["sku"],order)).fetchone(),
                            "这笔订单的同款商品已经登记，请先查找原事项",409)
                rt.register_purchase(body["item"],body["fields"])
                rt.state["registered"]=True
                if body.get("continue_claim"):
                    rt.activate("报销","已确认登记，继续核验")
                sessions.clear_memory(rt.state)
            elif action=="register":
                rt.state.update(registered=True,case_title=body["title"])
            elif action=="settlement":
                changed=db.execute("""UPDATE cases SET reimbursed_at=CASE WHEN ?
                    THEN coalesce(reimbursed_at,CURRENT_TIMESTAMP) ELSE NULL END,
                    version=version+1,updated_at=CURRENT_TIMESTAMP WHERE id=? AND version=?""",
                    (body["received"],rt.id,body["version"]))
                require(changed.rowcount,"事项已更新，请重新核对",409)
            else:
                require(False,"未知操作")
            rt.assessment_requested=True
        rt.events.append(dict(action=action,approved=approve))
        rt.checkpoint()
        result=dict(approved=approve,action=action,case_id=rt.id if rt.state.get("registered") else None)
        db.execute("UPDATE confirmations SET decision=?,operation_id=?,result=? WHERE id=?",
                   (approve,operation_id,sessions.encode(result),ident))
        return result


def settlement(rt,received):
    row=rt.store.db.execute("SELECT title,version,reimbursed_at FROM cases WHERE id=?",(rt.id,)).fetchone()
    require(row,"请先定位已登记的报销事项")
    require(bool(row["reimbursed_at"])!=received,"当前已经是该状态，无需重复操作",409)
    return dict(title=row["title"],received=received,version=row["version"])
