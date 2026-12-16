"""Context-local OTLP spans. Never record arguments, observations, exception text or user IDs."""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import secrets
import time
from urllib.parse import urlsplit
from urllib.request import getproxies_environment, proxy_bypass_environment

import httpx

log = logging.getLogger(__name__)
_current = ContextVar("labpilot_span", default=None)
_salt = secrets.token_bytes(32)


def _attr(key, value):
    return {"key": key, "value": {"stringValue": value}}


def send(payload):
    base = os.environ["LANGFUSE_BASE_URL"].strip().rstrip("/")
    url = urlsplit(base)
    local = url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
    if (not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or not (local or url.scheme == "https")):
        raise ValueError("invalid endpoint")
    secret = os.environ["LANGFUSE_SECRET_KEY"].strip()
    project = os.getenv("LANGFUSE_PROJECT_ID", "").strip()
    public = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
    if not secret or not (project or public):
        raise ValueError("missing project credentials")
    headers = {"x-langfuse-ingestion-version": "4"}
    auth = None
    if project:
        headers.update({"Authorization": "Bearer "+secret, "langfuse-project-id": project})
    else:
        auth = (public, secret)
    proxies = getproxies_environment()
    proxy = None
    if url.hostname not in ("localhost", "127.0.0.1", "::1") and not proxy_bypass_environment(url.hostname, proxies):
        proxy = proxies.get("https")
    with httpx.Client(timeout=8, proxy=proxy, trust_env=False, follow_redirects=False) as client:
        response = client.post(base+"/api/public/otel/v1/traces", auth=auth, headers=headers, json=payload)
        response.raise_for_status()
        if response.content and int(response.json().get("partialSuccess", {}).get("rejectedSpans", 0)):
            raise ValueError("partial export")


def _export(spans):
    payload = {"resourceSpans": [{
        "resource": {"attributes": [_attr("service.name", "labpilot-local")]},
        "scopeSpans": [{"scope": {"name": "labpilot.local"}, "spans": spans}]
    }]}
    directory = os.getenv("LAB_TRACE_DIR")
    if directory:
        try:
            root = Path(directory).expanduser()
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with (root/(spans[0]["traceId"]+".json")).open("x", encoding="utf8") as f:
                json.dump(payload, f, allow_nan=False)
        except Exception as exc:
            log.warning("本地追踪写入失败 (%s)", type(exc).__name__)
    if os.getenv("LAB_OTLP") == "1":
        try:
            send(payload)
        except Exception as exc:
            log.warning("Langfuse 追踪发送失败 (%s)", type(exc).__name__)


def mark_failed():
    current = _current.get()
    if current:
        current[2]["failed"] = True


def trace_id():
    current = _current.get()
    return current[1]["traceId"] if current else None


@contextmanager
def span(name, kind="span", *, root=False, session=None):
    # Names are static literals or validated against the tool registry by the caller.
    parent = _current.get()
    if parent is None and not (root and (os.getenv("LAB_TRACE_DIR") or os.getenv("LAB_OTLP") == "1")):
        yield {}
        return
    spans = parent[0] if parent else []
    attrs = [_attr("langfuse.observation.type", kind)]
    item = dict(traceId=trace_id() or secrets.token_hex(16), spanId=secrets.token_hex(8),
                name=name, kind=1, startTimeUnixNano=str(time.time_ns()), attributes=attrs)
    if parent:
        item["parentSpanId"] = parent[1]["spanId"]
    else:
        attrs.append(_attr("langfuse.trace.name", name))
    if session is not None:
        pseudonym = hmac.new(_salt, str(session).encode(), hashlib.sha256).hexdigest()[:24]
        attrs.append(_attr("session.id", pseudonym))
    spans.append(item)
    info = {}
    token = _current.set((spans, item, info))
    try:
        yield info
    except BaseException:
        info["failed"] = True
        raise
    finally:
        _current.reset(token)
        item.update(endTimeUnixNano=str(time.time_ns()), status={"code": 2 if info.get("failed") else 1})
        if info.get("failed"):
            attrs.append(_attr("langfuse.observation.level", "ERROR"))
        if kind == "generation":
            model = info.pop("model", "")
            attrs.append(_attr("langfuse.observation.model.name",
                               model if model in ("deepseek-chat","deepseek-flash","deepseek-reasoner",
                                                  "deepseek-v4-flash","deepseek-v4-pro") else "deepseek"))
            usage = {k: info.pop(k) for k in ("input","output") if type(info.get(k)) is int}
            if usage:
                attrs.append(_attr("langfuse.observation.usage_details", json.dumps(usage)))
        for key, value in info.items():
            if type(value) in (int, bool, float):
                attrs.append(_attr("langfuse.observation.metadata."+key, str(value)))
        if not parent:
            _export(spans)


def generate(name, provider, fn, messages, tools):
    with span(name, "generation") as info:
        info["model"] = getattr(provider, "model", "")
        from .guards import external, output
        filtered=[m if m.get("role")=="system" else dict(m,content=external(m.get("content"))) for m in messages]
        if filtered!=messages:
            info["filtered"]=True
        answer, usage = fn(filtered, tools)
        if isinstance(answer,dict) and isinstance(answer.get("content"),str):
            answer=dict(answer,content=output(answer["content"]))
        if isinstance(usage, dict):
            info.update(input=usage.get("prompt_tokens"), output=usage.get("completion_tokens"),
                        cached=usage.get("prompt_cache_hit_tokens"))
        return answer, usage
