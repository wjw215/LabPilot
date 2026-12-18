"""A single authenticated entry point. No workspace path or owner comes from a URL."""
import hashlib
import hmac
import re
import threading
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from ..local import web
from ..local.resources import Resources
from ..local.store import Store
from .accounts import Accounts, LIFETIME
from .leases import Limits

LOGIN = Path(__file__).with_name("login.html").read_text(encoding="utf8")


@dataclass
class Workspace:
    uid: str
    name: str
    limits: Limits

    def claim(self, case, *, turn):
        return self.limits.claim(self.uid, case, turn=turn)


def build(root, origin, *, limits=None, model_factory=web.DeepSeek, catalog=web.CATALOG,
          policies=web.DEMO):
    origin = origin.rstrip("/")
    url = urlsplit(origin)
    secure = url.scheme == "https"
    if (not url.hostname or url.username is not None or url.path or url.query or url.fragment
            or not (secure or (url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1")))):
        raise ValueError("请指定实验室 HTTPS 源地址，仅本机预览可用 HTTP")
    cookie = "__Host-labpilot" if secure else "labpilot-preview"
    accounts = Accounts(root)
    limits = limits or Limits()
    connections = {}
    workspaces = {}
    lock = threading.Lock()

    def workspace(uid, name):
        # One cache entry per provisioned user, never per browser, request or conversation.
        with lock:
            if uid not in workspaces:
                if not re.fullmatch("[0-9a-f]{32}", uid):
                    raise ValueError("用户标识无效")
                folder = root / "users" / uid
                with closing(Store(folder)) as store:
                    store.db.execute("PRAGMA journal_mode=WAL")
                child = web.build(folder, model_factory=model_factory,
                                  catalog=catalog, policies=policies, experience_dir=root,
                                  server=Workspace(uid, escape(name), limits))
                workspaces[uid] = child
            return workspaces[uid]

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            for resources in connections.values():
                resources.disconnect()
            if limits.redis is not None:
                limits.redis.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def access(request: Request, call_next):
        h, path = request.headers, request.url.path
        if (h.get("host") != url.netloc or h.get("origin", origin) != origin
                or h.get("sec-fetch-site", "none") not in ("none", "same-origin")):
            return JSONResponse({"detail":"请从实验室站点访问"}, 403)
        if request.method not in ("HEAD", "GET"):
            size = h.get("content-length", "0")
            maximum = 4096 if path == "/login" else 42*1024**2
            if not re.fullmatch(r"[0-9]{1,10}", size) or int(size) > maximum or "transfer-encoding" in h:
                return JSONResponse({"detail":"请求过大或缺少有效长度"}, 413)
        if path == "/login":
            if request.method == "POST" and h.get("origin") != origin:
                return JSONResponse({"detail":"请在本站登录"}, 403)
        else:
            token = request.cookies.get(cookie)
            user = await run_in_threadpool(accounts.identify, token)
            if not user:
                if path == "/" and request.method == "GET":
                    return RedirectResponse("/login", 303, headers={"Cache-Control":"no-store"})
                return JSONResponse({"detail":"请重新登录"}, 401)
            csrf = hashlib.sha256(("page:"+token).encode()).hexdigest()
            public_page = request.method == "GET" and (path == "/" or path.startswith("/assets/"))
            if not public_page and not hmac.compare_digest(h.get("x-labpilot","").encode(), csrf.encode()):
                return JSONResponse({"detail":"登录已变化，请刷新页面"}, 403)
            with lock:
                request.scope["labpilot.resources"]=connections.setdefault(csrf,Resources())
            request.scope.update({"labpilot.uid":user[0], "labpilot.name":user[1], "labpilot.csrf":csrf})
        response = await call_next(request)
        response.headers.update({"Cache-Control":"no-store", "X-Content-Type-Options":"nosniff",
                                 "Referrer-Policy":"same-origin"})
        response.headers.setdefault("Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        return response

    @app.get("/login")
    def login_form():
        return HTMLResponse(LOGIN.replace("__ERROR__", ""))

    @app.post("/login")
    async def login(request: Request):
        async with request.form(max_files=0, max_fields=2) as form:
            try:
                token = await run_in_threadpool(accounts.login, form.get("username",""), form.get("password",""))
            except HTTPException as exc:
                return HTMLResponse(LOGIN.replace("__ERROR__", exc.detail), exc.status_code)
        previous = request.cookies.get(cookie)
        if previous:
            await run_in_threadpool(accounts.logout, previous)
            with lock:
                old=connections.pop(hashlib.sha256(("page:"+previous).encode()).hexdigest(),None)
                if old:
                    old.disconnect()
        response = RedirectResponse("/", 303)
        response.set_cookie(cookie, token, max_age=LIFETIME, httponly=True, secure=secure, samesite="strict")
        return response

    @app.post("/logout")
    def logout(request: Request):
        accounts.logout(request.cookies[cookie])
        with lock:
            current = connections.pop(request.scope["labpilot.csrf"],None)
            if current:
                current.disconnect()
        response = JSONResponse({"ok":True})
        response.delete_cookie(cookie, secure=secure, httponly=True, samesite="strict")
        return response

    async def dispatch(scope, receive, send):
        if scope["type"] != "http":
            await send({"type":"websocket.close","code":1008})
            return
        if "labpilot.uid" not in scope:
            await JSONResponse({"detail":"请登录"}, 401)(scope, receive, send)
            return
        child = await run_in_threadpool(workspace, scope["labpilot.uid"], scope["labpilot.name"])
        await child(scope, receive, send)

    app.mount("/", dispatch)
    return app
