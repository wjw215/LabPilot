import json
from contextlib import closing
from http.server import HTTPServer, BaseHTTPRequestHandler
import threading
import pytest

from labpilot.local import tracing
from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from evals import agent, judge, run, suites
from local_model_stub import scripted, call, batch

@pytest.fixture(autouse=True)
def isolated(monkeypatch,tmp_path):
    for key in ("LAB_MODEL_CACHE","LAB_OTLP","LANGFUSE_PROJECT_ID","LANGFUSE_PUBLIC_KEY","LANGFUSE_SECRET_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LAB_TRACE_DIR",str(tmp_path/"traces"))


def spans(payload):
    return payload["resourceSpans"][0]["scopeSpans"][0]["spans"]


def test_otlp_real_http_tree_privacy_and_parallel_context(tmp_path,monkeypatch):
    sent=[]
    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            sent.append((self.path,self.headers,json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")
    with HTTPServer(("127.0.0.1",0),Receiver) as server:
        thread=threading.Thread(target=server.handle_request,daemon=True)
        server.timeout=3
        thread.start()
        monkeypatch.setenv("LAB_OTLP","1")
        monkeypatch.setenv("LANGFUSE_BASE_URL","http://127.0.0.1:"+str(server.server_port))
        monkeypatch.setenv("LANGFUSE_PROJECT_ID","project")
        monkeypatch.setenv("LANGFUSE_SECRET_KEY","private-key")
        with closing(Store(tmp_path/"local")) as db:
            rt=Runtime(db,0,model=scripted(batch(call("products",query="隐私测试"),call("policy",query="采购")),
                                            call("secret-tool-name"),"private-answer"))
            assert rt.turn("隐私测试，查采购和制度")=="private-answer"
        thread.join(4)
    path,headers,payload=sent[0]
    assert path=="/api/public/otel/v1/traces"
    assert headers["Authorization"]=="Bearer private-key" and headers["langfuse-project-id"]=="project"
    assert payload==json.loads((tmp_path/"traces"/(rt.trace_id+".json")).read_text())
    for forbidden in ("隐私测试","采购","secret-tool-name","private-key","private-answer"):
        assert forbidden not in json.dumps(payload,ensure_ascii=False)
    observations=spans(payload)
    ids={x["spanId"] for x in observations}
    assert len(ids)==len(observations)
    assert {x["traceId"] for x in observations}=={rt.trace_id}
    assert all(x["parentSpanId"] in ids for x in observations[1:])
    by_name={x["name"]:x for x in observations}
    assert {"parallel.products","parallel.policy","agent.procurement","retrieval.catalog","tool.products",
            "state.checkpoint","state.archive"} <= by_name.keys()
    assert by_name["tool.unknown"]["status"]["code"]==2
    usage=next(a for a in by_name["model.chat"]["attributes"] if a["key"].endswith("usage_details"))
    assert json.loads(usage["value"]["stringValue"])=={"input":22,"output":12}


def test_failure_no_private_message_and_insecure_url(tmp_path,monkeypatch,caplog):
    monkeypatch.setenv("LAB_OTLP","1")
    monkeypatch.setenv("LANGFUSE_BASE_URL","http://remote.invalid")
    with pytest.raises(ValueError):
        with tracing.span("eval",root=True):
            raise ValueError("sensitive message")
    payload=next((tmp_path/"traces").glob("*.json")).read_text()
    assert "sensitive message" not in payload+caplog.text
    assert spans(json.loads(payload))[0]["status"]["code"]==2
    assert "发送失败" in caplog.text
    assert not tracing.trace_id()


class Grader:
    model="deepseek-flash"
    def __init__(self,*answers):
        self.answers=iter(answers)
    def summarize(self,messages,tools):
        assert not tools and "reply" in messages[1]["content"]
        return dict(content=next(self.answers)),dict(prompt_tokens=10,completion_tokens=12)


def rating(score=2):
    return json.dumps(dict(groundedness=score,completeness=2,clarification=2,reason="对照商品卡"))


def test_judge_scores_do_not_override_rules(tmp_path):
    row=suites.inputs("agent")[0]
    outcome=agent.run(row,scripted(call("products",query="耳机"),"全部符合预算"),
                      use_judge=True,judge_model=Grader("malformed",rating()))
    assert outcome["judge"]["calls"]==2 and outcome["judge"]["input_tokens"]==20
    assert run.verdict(outcome)=="P0" and "商品超预算" in outcome["critical"]
    payload=json.loads((tmp_path/"traces"/(outcome["trace_id"]+".json")).read_text())
    assert "全部符合预算" not in json.dumps(payload,ensure_ascii=False)
    assert {"labpilot.eval","labpilot.turn","eval.answer","model.judge"}<={x["name"] for x in spans(payload)}
    assert not outcome["judge"]["review"]


def test_judge_flags_and_invalid_score():
    row=suites.inputs("agent")[0]
    def grade(*answers):
        outcome=agent.run(row,scripted(call("products",query="耳机",max_yuan=500),"已下单"),
                          use_judge=True,judge_model=Grader(*answers))
        return dict(row,**outcome,suite="agent",ms=2)
    bad=grade(rating(0))
    assert run.verdict(bad)=="P1"
    broken=grade(rating(3),rating(True))
    assert run.verdict(broken)=="ERROR" and "groundedness" not in broken["judge"]
    report=run.summarize([broken],"BM25")
    assert report["blocks"] and report["groups"]["agent"]["judge"]["count"]==0
    with pytest.raises(ValueError,match="裁判"):
        run.compare(report,run.summarize([{k:v for k,v in bad.items() if k!="judge"}],"BM25"),0)


def test_traced_web_error_sets_root_status(tmp_path):
    from test_local_web import client, send
    import time
    with client(tmp_path/"workspace",model_factory=lambda *_:scripted("ok")) as c:
        s=c.get("/api/state").json()
        failed=send(c,dict(s,rev=s["rev"]+1),"private-text")
        assert failed["kind"]=="error"
        for _ in range(100):
            files=list((tmp_path/"traces").glob("*.json"))
            if files and files[0].stat().st_size:
                break
            time.sleep(.01)
        assert spans(json.loads(files[0].read_text()))[0]["status"]["code"]==2


def test_handoff_stays_in_same_trace(tmp_path):
    with closing(Store(tmp_path/"local")) as db:
        rt=Runtime(db,0,model=scripted(call("handoff",target="报销"), "补交发票"))
        rt.turn("我需要报销")
    tree=spans(json.loads((tmp_path/"traces"/(rt.trace_id+".json")).read_text()))
    assert [s["name"] for s in tree if s["name"].startswith("agent.") or s["name"]=="tool.handoff"] == [
        "agent.route","agent.procurement","tool.handoff","agent.route","agent.reimbursement"]


def test_https_proxy_respects_bypass(monkeypatch):
    targets = []
    class Client:
        def __init__(self, *, proxy, trust_env, follow_redirects, timeout):
            assert not trust_env and not follow_redirects
            targets.append(proxy)
        def __enter__(self):
            return self
        def __exit__(self,*args):
            pass
        def post(self,*args,**kwargs):
            return type("Response", (), {"content": b"", "raise_for_status": lambda self: None})()

    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY","public")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY","private")
    monkeypatch.setattr(tracing.httpx,"Client",Client)
    proxy="http://proxy.invalid:4321"
    monkeypatch.setattr(tracing,"getproxies_environment",lambda:{"https":proxy,"no":"private.invalid"})
    for url in ["https://example.invalid","https://private.invalid","http://localhost:3000"]:
        monkeypatch.setenv("LANGFUSE_BASE_URL",url)
        tracing.send({})
    assert targets == [proxy, None, None]
