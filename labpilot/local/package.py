"""Verified local exports. Never pass private paths or evidence to the model."""
import hashlib
import shutil
import tempfile
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from ..domain import digest, require
from ..workbook import workbook
from .ledger import records
from .sessions import transaction
from .store import dump
from .tracing import span

FILENAME = "报销材料.zip"


def _manifest(rt, report):
    docs = rt.store.documents(rt.state["docs"])
    for doc in docs:
        doc["name"] = doc["name"].replace("\\", "_").replace("/", "_")
    title = (rt.state.get("reported_purchase") or {}).get("title") or rt.state["category"] + "报销"
    return dict(id=rt.id, title=title, name="本人", category=rt.state["category"],
                confirmed=sorted(rt.state.get("confirmed", [])), note="个人整理，待人工核实",
                cents=report["paid_cents"], docs=docs, purchase=records(rt.store.db, rt.id)["purchase"])


def _checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _cached(rt, manifest):
    row = rt.store.db.execute(
        "SELECT folder, checksum FROM case_packages WHERE task=? AND fingerprint=?",
        (rt.id, digest(manifest.encode()))).fetchone()
    if not row or Path(row["folder"]).name != row["folder"] or not row["folder"].startswith(f"case-{rt.id}-"):
        return None
    path = rt.store.root / row["folder"] / FILENAME
    try:
        if (not path.parent.is_symlink() and not path.is_symlink() and path.is_file()
                and _checksum(path) == row["checksum"]):
            return path
    except OSError:
        pass
    return None


def ready(rt, report):
    """State reads never create a new package."""
    if not report or report["issues"] or rt.state["pending"]:
        return False
    return _cached(rt, dump(_manifest(rt, report))) is not None


def _write(rt, case, manifest):
    db = rt.store.db
    folder = Path(tempfile.mkdtemp(prefix=f"case-{rt.id}-", dir=rt.store.root))
    path = folder / FILENAME
    try:
        with ZipFile(path, "x", ZIP_DEFLATED) as out:
            for doc in case["docs"]:
                blob = db.execute("SELECT raw FROM evidence WHERE id=?", (doc["id"],)).fetchone()[0]
                out.writestr(f"{doc['kind']}/{doc['id']}-{doc['name']}", blob)
            out.writestr("清单.json", manifest)
            out.writestr("报销明细.xlsx", workbook(case))
        # Publish only after all members have been read back and CRC-checked.
        with ZipFile(path) as bundle:
            bundle.extractall(folder)
        db.execute("""INSERT OR REPLACE INTO case_packages(task,fingerprint,folder,checksum)
                      VALUES(?,?,?,?)""", (rt.id, digest(manifest.encode()), folder.name, _checksum(path)))
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return path


def export(rt):
    """Manual CLI and browser downloads return just the verified path."""
    return prepare(rt)[0]


@span("reimbursement.package", "tool")
def prepare(rt, *, request=None) -> tuple[Path, bool]:
    """Serialize publication and recheck even a cached download against the originals."""
    db = rt.store.db
    with transaction(db):
        require(not rt.store.interactive or rt.state.get("registered"),"请先确认建档",409)
        row = db.execute("SELECT rev FROM tasks WHERE id=?", (rt.id,)).fetchone()
        require(row and row["rev"] == rt.rev, "材料已变化，请重新加载", 409)
        if request is None:
            require(not rt.state["pending"], "请等待本次核对完成", 409)
        else:
            require(request and rt.state["pending"] == request, "只接受本轮用户提出的导出请求", 409)
        report = rt.report()
        require(not report["issues"], "；".join(report["issues"]))
        require(rt.state["docs"] and report["paid_cents"], "缺少可核验的凭证或金额")
        case = _manifest(rt, report)
        for doc in case["docs"]:
            row = db.execute("""SELECT e.raw FROM evidence e JOIN links l ON l.evidence=e.id
                                WHERE e.id=? AND l.task=?""", (doc["id"], rt.id)).fetchone()
            require(row and digest(row[0]) == doc["sha"], "原件校验失败")
        manifest = dump(case)
        cached = _cached(rt, manifest)
        if cached:
            return cached, True
        return _write(rt, case, manifest), False
