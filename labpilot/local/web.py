"""Private loopback client for the personal assistant. No access to legacy accounts."""
import argparse
import json
import os
import queue
import secrets
import threading
import webbrowser
from contextvars import ContextVar, copy_context
from contextlib import closing, nullcontext
from datetime import date
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, Request, HTTPException, Form, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr

from ..domain import ROOT, LIMIT, require, digest
from ..mailbox import providers
from .package import export, ready
from .expenses import CATEGORIES, KINDS
from .model import DeepSeek
from .school import default_folder
from .resources import Resources
from .tracing import span, trace_id, mark_failed
from .runtime import Runtime, DEMO
from .store import Store, dump
from .tools import default_catalog, CATALOG, Select, PurchaseFields
from .ledger import records
from . import experience, product_media, sessions, confirmations, vision

DIST=ROOT/"web"/"local-dist"


class EditChat(BaseModel):
    revision: int = Field(ge=0)
    title: str | None = Field(default=None,max_length=70)
    pinned: bool | None = Field(default=None,strict=True)


class Decision(BaseModel):
    task:int=Field(gt=0)
    session_id:int=Field(gt=0)
    id:str=Field(max_length=64)
    operation_id:str=Field(min_length=1,max_length=100)
    approve:bool=Field(strict=True)


class MailQuery(BaseModel):
    session_id:int=Field(gt=0)
    task:int=Field(gt=0)
    focus_version:int
    rev:int
    start:date|None=None
    end:date|None=None
    subject:str=Field(default="",max_length=100)
    offset:int=Field(default=0,ge=0)
    token:str=""
    ids:list[str]=Field(default_factory=list,max_length=10)
    vision_ids:list[str]=Field(default_factory=list,max_length=10)


class Focus(BaseModel):
    session_id: int = Field(gt=0)
    focus_version: int = Field(ge=0)
    task: int = Field(gt=0)
    rev: int = Field(ge=0)
    target: int = Field(ge=0)
    target_rev: int | None = Field(default=None, ge=0)


class Account(BaseModel):
    address: str=Field(max_length=254)
    secret: SecretStr=Field(max_length=500)


class RecommendationFeedback(BaseModel):
    model_config = {"extra":"forbid", "strict":True}
    session_id: int = Field(gt=0)
    display: int = Field(gt=0)
    vote: int = Field(ge=-1, le=1)


class PurchaseUpdate(Select, PurchaseFields):
    rev: int = Field(ge=0)


class Settlement(BaseModel):
    rev: int = Field(ge=0, strict=True)
    received: bool = Field(strict=True)


class Change(BaseModel):
    action: str
    rev: int
    key: int
    kind: str=""
    cents: int|None=Field(default=None,gt=0,le=99999999999,strict=True)
    merchant: str=Field(default="",max_length=100)
    ref: str=Field(default="",max_length=100)
    number: str=Field(default="",max_length=100)
    dates: list[date]=Field(default_factory=list,max_length=6)


def build(root,port=8212,resources=None,model_factory=DeepSeek,catalog=CATALOG,policies=DEMO,*,server=None,
          experience_dir=None,reflector_factory=None):
    bank=(experience_dir or root)/"experience.sqlite3"
    if reflector_factory is None and model_factory is DeepSeek:
        reflector_factory=DeepSeek
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    current=ContextVar("resources",default=resources or Resources())
    token=app.state.token=secrets.token_urlsafe(32)
    host=f"127.0.0.1:{port}"
    lock=threading.Lock()
    runs={}
    owners={}

    @app.middleware("http")
    async def secure(request:Request,call_next):
        h=request.headers
        if server:
            # Only the authenticated dispatcher sets this scope, never a client header.
            if request.scope.get("labpilot.uid") != server.uid:
                return JSONResponse({"detail":"请先登录"},401)
            current.set(request.scope["labpilot.resources"])
        elif (h.get("host")!=host or h.get("origin","http://"+host)!="http://"+host or
            h.get("sec-fetch-site","none") not in ("none","same-origin") or
            (request.url.path.startswith("/api/") and h.get("x-labpilot")!=token)):
            return JSONResponse({"detail":"访问已失效，请刷新本机页面"},403)
        if not h.get("content-length","0").isdigit() or int(h.get("content-length","0"))>42*1024**2:
            return JSONResponse({"detail":"请求太大，请拆分材料"},413)
        response=await call_next(request)
        response.headers.update({"Cache-Control":"no-store","X-Content-Type-Options":"nosniff",
            "Content-Security-Policy":"default-src 'self'; img-src 'self' https://img.alicdn.com https://cbu01.alicdn.com; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'",
            "Referrer-Policy":"no-referrer"})
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request,exc):
        return JSONResponse({"detail":"请核对格式、日期和金额"},422)

    @app.get("/")
    def index(request:Request):
        page=(DIST/"local.html").read_text()
        if server:
            page=page.replace("</head>",f'<meta name="lp-user" content="{server.name}"></head>')
        return HTMLResponse(page.replace("__LP_TOKEN__",request.scope.get("labpilot.csrf",token)))

    def claim(case=None,*,turn=True):
        return server.claim(case,turn=turn) if server else nullcontext()

    def runtime(db,task,**kw):
        if task and kw.get("session_id") is None:
            matches=db.db.execute("SELECT count(*) FROM sessions WHERE active_case_id=?",(task,)).fetchone()[0]
            require(matches<=1,"多段对话正在处理这笔事项，请刷新后选择对话",409)
        rt=Runtime(db,task,catalog=catalog,policy_dir=policies,resources=current.get(),**kw)
        rt.experience_path=bank
        return rt

    def reserve_case(run,target):
        with lock:
            require(owners.get(target,run)==run,"目标事项正在其他窗口运行",409)
            owners[target]=run

    def release(run):
        with lock:
            runs.pop(run,None)
            for key in [k for k,owner in owners.items() if owner==run]:
                del owners[key]

    def sidebar(db):
        return sessions.sidebar(db.db)

    @app.get("/api/home")
    def home():
        with closing(Store(root)) as db:
            account=current.get().account
            return dict(id=0,session_id=0,focus_version=0,rev=0,docs=[],trace=[],cases=[],messages=[],
                category="",pending="",history=sidebar(db),workbench=sessions.workbench(db.db,policies),
                categories=CATEGORIES,kinds=KINDS,preferences=db.preferences(),domains=list(providers()),
                demo=policies==DEMO,vision=vision.enabled(),account=account.address if account else "")

    def view(rt, *, current_reply=None):
        db=rt.store
        history=sidebar(db)
        messages=[dict(json.loads(r["body"]),case_id=r["task"]) for r in db.db.execute(
            "SELECT task,body FROM dialogue WHERE session_id=? ORDER BY id",(rt.session_id,))]
        if current_reply and messages and messages[-1]["text"]==current_reply[0]:
            messages[-1].update(cards=rt.cards,reply=current_reply[1])
        state=rt.state
        account=current.get().account
        docs=db.documents(state["docs"])
        book=records(db.db,rt.id)
        report=rt.report() if docs else None
        return dict(id=rt.id,case_id=rt.id if state.get("registered") else None,
            confirmation=confirmations.pending(rt),vision=vision.enabled(),rev=rt.rev,session_id=rt.session_id,focus_version=rt.focus_version,
            workbench=sessions.workbench(db.db, rt.policy_dir),
            history=history,cases=sessions.related(db.db,rt.session_id),
            messages=messages,docs=docs,votes=experience.votes(db.db,messages),
            product_media=product_media.for_messages(rt.catalog,messages),
            active_display=(dict(display=state["display"],items=db.products(rt.id,state["display"]))
                            if state.get("display") and not book.get("purchase") else None),
            **book, selected=state.get("selected"),
            category=state["category"],categories=CATEGORIES,kinds=KINDS,agent=state["agent"],
            pending=state["pending"] if state.get("pending_session",rt.session_id)==rt.session_id else "",report=report,
            package_ready=bool(state.get('registered') and ready(rt,report)),
            confirmed=state.get("confirmed",[]),preferences=db.preferences(),domains=list(providers()),
            account=account.address if account else "",demo=policies==DEMO,
            trace=[json.loads(r[0]) for r in db.db.execute(
                "SELECT event FROM traces WHERE task=? ORDER BY rowid DESC LIMIT 25",(rt.id,))][::-1])

    @app.post("/api/deepseek/check")
    def check_deepseek():
        with claim():
            return model_factory(lambda *_: None, lambda: None).check_connection()

    @app.get("/api/context/{task}")
    def context(task:int,session_id:int|None=None,focus_version:int|None=None):
        with closing(Store(root)) as db:
            rt=runtime(db,task,session_id=session_id,focus_version=focus_version)
            if not rt.state["agent"]:
                rt.state["agent"]="采购"
            msgs=rt.messages("【下一条输入】")
            return dict(history=msgs[1:-1],context=json.loads(msgs[-1]["content"])["context"])

    @app.get("/api/state")
    def state(task:int|None=None,session_id:int|None=None):
        with closing(Store(root)) as db:
            return view(runtime(db,task,session_id=session_id))

    @app.post("/api/new")
    def new():
        return state(0)

    @app.patch("/api/sessions/{sid}")
    def edit_chat(sid:int,data:EditChat):
        with closing(Store(root)) as db:
            sessions.manage(db.db,sid,data.revision,title=data.title,pinned=data.pinned)
            return sidebar(db)

    @app.delete("/api/sessions/{sid}")
    def remove_chat(sid:int,revision:int):
        with closing(Store(root)) as db,sessions.transaction(db.db):
            row=db.db.execute("SELECT active_case_id FROM sessions WHERE id=?",(sid,)).fetchone()
            with lock:
                require(not row or row[0] not in owners,"正在执行任务，请等本轮结束后删除",409)
            with claim(row[0] if row else sid,turn=False):
                sessions.manage(db.db,sid,revision,delete=True)
            return sidebar(db)

    @app.get("/api/cases")
    def cases():
        with closing(Store(root)) as db:
            return db.history()

    @app.post("/api/focus")
    def focus(data:Focus):
        with closing(Store(root)) as db:
            rt=runtime(db,data.task,session_id=data.session_id,focus_version=data.focus_version)
            require(rt.rev==data.rev, "事项已变化，请刷新",409)
            keys={rt.id,data.target}-{0}
            with lock:
                require(keys.isdisjoint(owners),"事项正在处理中",409)
                for key in keys:
                    owners[key]=None
            try:
                with claim(rt.id,turn=False) as lease:
                    if server:
                        lease.session(data.session_id)
                        rt.reserve=lease.reserve
                    rt.focus(data.target,data.target_rev)
            finally:
                with lock:
                    for key in keys:
                        del owners[key]
            return view(rt)

    @app.post("/api/mail")
    def connect(data:Account):
        current.get().connect(data.address.strip(),data.secret.get_secret_value())
        return {"ok":True}

    @app.delete("/api/mail")
    def disconnect():
        current.get().disconnect()
        return {"ok":True}

    @app.post("/api/confirm")
    def confirm(data:Decision):
        with claim(data.task,turn=False) as lease,closing(Store(root)) as db:
            if lease:
                lease.session(data.session_id)
                db.write_guard=lease.verify
            with sessions.transaction(db.db):
                rt=runtime(db,data.task,session_id=data.session_id)
                decision=confirmations.decide(rt,data.id,data.operation_id,data.approve)
            return dict(view(rt),decision=decision)

    @app.post("/api/mail/{step}")
    def mail(step:str,data:MailQuery):
        with closing(Store(root)) as db:
            rt=runtime(db,data.task,session_id=data.session_id,focus_version=data.focus_version)
            require(rt.rev==data.rev and rt.state["agent"]=="报销" and not rt.state.get("pending"),
                    "请在报销对话中重新查询",409)
            auth=current.get()
            if step=="search":
                require(data.start and data.end,"请选择日期")
                return auth.search(rt,data.start,data.end,data.subject,data.offset)
            if step=="parts":
                return auth.attachments(rt,data.token,data.ids)
            require(step=="stage","操作不存在",404)
            return auth.stage(rt,data.token,data.ids,data.vision_ids)

    @app.post("/api/preferences")
    def add(text:str=Form()):
        with closing(Store(root)) as db:
            db.preference(text)
            return db.preferences()

    @app.delete("/api/preferences/{key}")
    def forget(key:int):
        with closing(Store(root)) as db, db.db:
            db.db.execute("DELETE FROM prefs WHERE id=?",(key,))
            return db.preferences()

    @app.post("/api/recommendation-feedback")
    def feedback(data:RecommendationFeedback, background:BackgroundTasks):
        with closing(Store(root)) as db, db.db:
            db.db.execute("BEGIN IMMEDIATE")
            job=experience.record(db.db,bank,data.session_id,data.display,data.vote)
        if job:
            background.add_task(experience.reflect,bank,job,reflector_factory)
        return dict(vote=data.vote)

    @app.post("/api/purchase/{task}")
    def purchase(task:int, data:PurchaseUpdate,session_id:int|None=None,focus_version:int|None=None):
        with claim(task,turn=False) as lease, closing(Store(root)) as db, db.db:
            if lease:
                db.write_guard=lease.verify
                if session_id:
                    lease.session(session_id)
            db.db.execute("BEGIN IMMEDIATE")
            rt=runtime(db,task,session_id=session_id,focus_version=focus_version)
            s=rt.state
            require(rt.rev==data.rev and not s["pending"], "本事项已更新或正在处理，请刷新后再试", 409)
            old=s.get("reported_purchase")
            item=old or rt.purchase_item(data.sku)
            require(item["sku"]==data.sku, "请选择当前事项的商品", 409)
            confirmations.propose(rt,"purchase",dict(title=item["title"],item=item,
                fields=data.model_dump(mode="json",exclude={"rev","sku"},exclude_unset=True)))
            return view(rt)

    @app.post("/api/reimbursement/{task}")
    def settle(task:int, data:Settlement,session_id:int|None=None,focus_version:int|None=None):
        with claim(task,turn=False) as lease, closing(Store(root)) as db, db.db:
            if lease:
                db.write_guard=lease.verify
                if session_id:
                    lease.session(session_id)
            db.db.execute("BEGIN IMMEDIATE")
            rt=runtime(db,task,session_id=session_id,focus_version=focus_version)
            require(rt.rev==data.rev and not rt.state["pending"], "事项已更新或正在处理",409)
            confirmations.propose(rt,"settlement",confirmations.settlement(rt,data.received))
            return view(rt)

    @app.post("/api/change/{task}")
    def change(task:int,data:Change,session_id:int|None=None,focus_version:int|None=None):
        with claim(task,turn=False) as lease, closing(Store(root)) as db, db.db:
            if lease:
                db.write_guard=lease.verify
                if session_id:
                    lease.session(session_id)
            db.db.execute("BEGIN IMMEDIATE")
            rt=runtime(db,task,session_id=session_id,focus_version=focus_version)
            require(rt.rev==data.rev,"材料已更新，请刷新页面",409)
            s=rt.state
            require(data.key in s["docs"],"本事项没有该材料")
            if data.action=="detach":
                rt.detach(data.key)
            else:
                if data.action=="confirm":
                    require(data.key in rt.report()["missing_refs"],"无需单独确认")
                    s["confirmed"]=list(set(s.get("confirmed",[])+[data.key]))
                else:
                    require(data.action=="edit" and data.kind in KINDS,"请核对材料类型")
                    fields=data.model_dump(mode="json",exclude={"key","rev","action"})
                    fields.update(method="手动核对")
                    db.db.execute("UPDATE evidence SET parsed=? WHERE id=?",(dump(fields),data.key))
                    sessions.clear_memory(s)
                    s.update(confirmed=[],pending="")
                s["status"]="待补充或核对" if rt.report()["issues"] else "可导出"
                rt.events.append({"document":data.key,"action":data.action})
                rt.checkpoint()
            if s["docs"] and not s.get("registered"):
                confirmations.propose(rt,"register",dict(title=s.get("label") or s["category"]+"报销"))
            return view(rt)

    @app.post("/api/export/{task}")
    def download(task:int,rev:int,session_id:int|None=None,focus_version:int|None=None):
        with claim(task,turn=False) as lease, closing(Store(root)) as db,db.db:
            if lease:
                db.write_guard=lease.verify
                if session_id:
                    lease.session(session_id)
            db.db.execute("BEGIN IMMEDIATE")
            rt=runtime(db,task,session_id=session_id,focus_version=focus_version)
            require(rt.rev==rev,"材料已变化，请刷新页面",409)
            return FileResponse(export(rt),filename=f"LabPilot-{task}.zip",media_type="application/zip")

    @app.post("/api/stop/{run}")
    def stop(run:str):
        with lock:
            if run in runs:
                runs[run].set()
        return {"ok":True}

    @app.post("/api/run")
    async def run(request:Request,task:int=Form(),rev:int=Form(),run:str=Form(max_length=90),text:str=Form(max_length=2000),
            session_id:int|None=Form(None),focus_version:int|None=Form(None),
            category:str=Form(""),ticket:str=Form(""),ids:list[str]=Form([]),
            vision_indexes:list[int]=Form([]), files:list[UploadFile]=[]):
        # Reject retired clients before they can unintentionally submit data to DeepSeek.
        require("cloud" not in await request.form(),"对话仅支持 DeepSeek，请刷新页面后重新发送",422)
        require(len(files)<=20,"一次最多上传 20 个文件")
        raw=[]
        for f in files:
            data=await f.read(LIMIT+1)
            require(0<len(data)<=LIMIT,"文件为空或超过 8 MB")
            raw.append((f.filename or "",data))
        if server:
            require(task>0,"请先创建对话")
        out=queue.Queue()
        cancel=threading.Event()
        with lock:
            require(run not in runs and task not in owners,"本事项正在运行，请稍后重试",409)
            if session_id:
                key=("session",session_id)
                require(key not in owners,"对话正在运行",409)
                owners[key]=run
            owners[task]=run
            runs[run]=cancel
        try:
            lease=await run_in_threadpool(claim,task) if server else None
        except BaseException:
            release(run)
            raise

        def reserve(target):
            if lease:
                lease.reserve(target)
            reserve_case(run,target)

        def emit(kind,value):
            out.put(dump(dict(kind=kind,value=value))+"\n")

        def check():
            if lease:
                lease.check()
            require(not cancel.is_set(),"已停止，可继续处理已保存的材料",409)

        @span("labpilot.chat", "chain", root=True, session=(server.uid,session_id) if server and session_id else session_id)
        def worker():
            try:
                with closing(Store(root)) as db:
                    if lease:
                        db.write_guard=lease.verify
                    rt=runtime(db,task,emit=emit,check=check,session_id=session_id,focus_version=focus_version)
                    require(rt.rev==rev,"对话已变化，请刷新页面",409)
                    require(not rt.state.get("pending") or rt.state.get("pending_session")==rt.session_id,
                            "另一对话正在处理这笔事项",409)
                    rt.reserve=reserve
                    if lease:
                        lease.session(rt.session_id)
                    rt.model=model_factory(emit,check)
                    check()
                    require(all(0<=i<len(raw) for i in vision_indexes),"请重新选择需视觉识别的文件")
                    rt.vision_files={digest(raw[i][1]) for i in vision_indexes}
                    uploads=raw
                    if ticket:
                        emit("progress","正在读取所选附件")
                        with span("attachments.accept"):
                            require(not raw,"请单独确认预览材料")
                            uploads=current.get().reviewed(rt,ticket,ids)
                    reply=rt.turn(text,rawfiles=uploads,expense_type=category or None)
                    result=view(rt,current_reply=(text,reply))
                    # A command response may initiate one download. History and page loads never do.
                    if rt.package_path and result["package_ready"]:
                        result["download_package"] = True
                    if trace_id():
                        result["trace_id"]=trace_id()
                    emit("done",result)
            except HTTPException as exc:
                mark_failed()
                emit("error",exc.detail)
            except Exception as exc:
                mark_failed()
                emit("error","处理未完成，请检查数据或重试（"+type(exc).__name__+"）")
            finally:
                if lease:
                    lease.close()
                release(run)
                out.put(None)

        def stream():
            try:
                while True:
                    try:
                        item=out.get(timeout=1)
                    except queue.Empty:
                        yield "\n"
                        continue
                    if item is None:
                        return
                    yield item
            finally:
                cancel.set()

        try:
            threading.Thread(target=copy_context().run,args=(worker,),daemon=True).start()
        except Exception:
            release(run)
            if lease:
                lease.close()
            raise
        return StreamingResponse(stream(),media_type="application/x-ndjson")

    app.mount("/assets",StaticFiles(directory=DIST/"assets",check_dir=False))
    return app


def main():
    import uvicorn
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,default=ROOT/"data"/"local")
    parser.add_argument("--allow-dir",type=Path)
    parser.add_argument("--policies",type=Path,default=default_folder(DEMO))
    parser.add_argument("--catalog",type=Path,default=default_catalog())
    parser.add_argument("--port",type=int,default=8212)
    parser.add_argument("--no-browser",action="store_true")
    args=parser.parse_args()
    if not (DIST/"local.html").is_file():
        raise SystemExit("请先进入 web 执行 npm ci 和 npm run build:local")
    app=build(args.root,args.port,Resources(args.allow_dir),catalog=args.catalog,policies=args.policies)
    if not args.no_browser:
        threading.Timer(1,webbrowser.open,args=(f"http://127.0.0.1:{args.port}/",)).start()
    uvicorn.run(app,host="127.0.0.1",port=args.port,proxy_headers=False,access_log=False)


if __name__=="__main__":
    main()
