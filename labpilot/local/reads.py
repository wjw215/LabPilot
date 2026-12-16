"""Bounded read fan-out. Only the runtime thread applies observations to state."""
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from .tracing import span
from functools import partial

from pydantic import ValidationError

from .history import ranked
from .tools import TOOLS, allowed_tools

# Each read writes a different result slot in the serial commit phase.
INDEPENDENT = frozenset({"products", "policy", "search_cases"})


def search_snapshot(path, case_id, query, text):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return ranked(db, case_id, query, text)


def _read(name, fn):
    with span("parallel."+name, "retriever"):
        return fn()


def prepare(rt, calls, catalog_search, retrieve):
    if len(calls) < 2:
        return {}
    jobs = {}
    permitted = allowed_tools(rt.state["agent"], rt.read_only, rt.switched)
    for call in calls:
        fn = call["function"]
        name = fn["name"]
        if name in jobs or name not in INDEPENDENT or name not in permitted:
            return {}
        try:
            args = TOOLS[name][0].model_validate_json(fn["arguments"])
        except ValidationError:
            return {}
        if name == "products":
            jobs[name] = partial(catalog_search, rt.catalog, *args.search_args())
        elif name == "policy":
            if args.as_of not in (None, rt.policy_day):
                return {}
            jobs[name] = partial(retrieve, rt.policy_dir, args.query, rt.policy_day)
        else:
            if rt.resumed or args.intent == "resume":
                return {}
            jobs[name] = partial(search_snapshot, rt.store.root/"local.sqlite3",
                                 rt.id, args, rt.state["pending"])
    rt.check()
    rt.emit("progress", "正在并行查询，按请求顺序整理结果")
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {name: pool.submit(copy_context().run, _read, name, fn) for name, fn in jobs.items()}
    rt.check()
    rt.events.append(dict(parallel=list(jobs), ms=round((time.monotonic()-start)*1000)))
    return futures
