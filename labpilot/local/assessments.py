"""Materialized, read-only case summaries. Never run verification in a lookup."""
import json

from fastapi import HTTPException

from ..domain import digest, require
from .store import dump
from .validity import files, signature, today


def policy_version(folder, state):
    return policy_versions(folder)(state)


def policy_versions(folder):
    """Hash the local corpus once per lookup, even when showing many records."""
    try:
        stamp = signature(files(folder))
    except (HTTPException, OSError):
        return lambda state: None
    root, current = str(folder.resolve()), today()

    def version(state):
        day = state.get("policy_as_of") if state.get("policy_pinned") else current
        return digest(dump([root, stamp, day]).encode())
    return version


def refresh(rt, previous, revision, events):
    """Called in the same write transaction as case links, corrections and index."""
    state, db = rt.state, rt.store.db
    if not state.get("registered"):
        return
    changed = any(previous.get(key) != state.get(key)
                  for key in ("docs", "category", "confirmed", "reported_purchase"))
    correction = any(e.get("action") in ("edit", "confirm") or e.get("detached") for e in events)
    if changed or correction:
        db.execute("DELETE FROM case_assessments WHERE case_id=?", (rt.id,))
    if not (rt.assessment_requested or correction or (changed and state["agent"] == "报销")):
        return
    if not state["docs"] and not (state.get("reported_purchase") and
            db.execute("SELECT 1 FROM reimbursements WHERE id=?", (rt.id,)).fetchone()):
        return
    stamp = policy_version(rt.policy_dir, state)
    if stamp is None:
        db.execute("DELETE FROM case_assessments WHERE case_id=?", (rt.id,))
        return
    report = rt.report()
    docs = rt.store.documents(state["docs"])
    missing = [i for i in report["issues"] if i.startswith(("缺少", "请补", "请提供"))]
    db.execute("""INSERT OR REPLACE INTO case_assessments
        (case_id, evidence_revision, policy_version, missing_documents, issues, paid_cents,
         kinds, assessment_status, verified_at)
        VALUES (?,?,?,?,?,?,?,?,strftime('%Y-%m-%dT%H:%M:%fZ','now'))""",
        (rt.id, revision, stamp, dump(missing), dump(report["issues"]), report["paid_cents"],
         dump(sorted({d["kind"] for d in docs})), "待补充或核对" if report["issues"] else "核验通过"))


def read_summary(rt, item):
    """One SQLite snapshot for the revision, pending guard and assessment."""
    row = rt.store.db.execute("""SELECT t.rev, json_extract(t.state,'$.pending') pending,
              json_extract(t.state,'$.policy_as_of') policy_as_of,
              json_extract(t.state,'$.policy_pinned') policy_pinned, a.*, r.reimbursed_at
              FROM tasks t LEFT JOIN case_assessments a ON a.case_id=t.id
              LEFT JOIN reimbursements r ON r.id=t.id WHERE t.id=?""",
              (item["id"],)).fetchone()
    require(row and row["rev"] == item["rev"] and not row["pending"],
            "旧事项已变化或仍有未完成操作，请打开后核对", 409)
    result = dict(case_id=item["id"], title=item["title"], read_only=True)
    if row["reimbursed_at"]:
        result["reimbursed_by_user"] = True
    if not row["policy_version"] or row["policy_version"] != policy_version(rt.policy_dir, dict(row)):
        return dict(result, valid=False, paid_cents=None, kinds=[],
                    issues=["尚无有效核验结果，请说“重新核验这笔费用”。"])
    return dict(result, valid=True, verified_at=row["verified_at"],
                evidence_revision=row["evidence_revision"], status=row["assessment_status"],
                missing_documents=json.loads(row["missing_documents"]), issues=json.loads(row["issues"]),
                paid_cents=row["paid_cents"], kinds=json.loads(row["kinds"]))
