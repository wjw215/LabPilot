"""Exercise credentials, routing to the configured HTTPS proxy and the private probe."""
import socket

import httpx
import pytest
from fastapi import HTTPException

from labpilot.local.model import DeepSeek, deepseek_proxy
from test_local_web import client


@pytest.fixture(autouse=True)
def clean(monkeypatch,tmp_path):
    monkeypatch.setenv("HOME",str(tmp_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY","sk-test-credential")
    monkeypatch.setenv("LAB_LOCAL_MODEL","deepseek-flash")
    for name in ["https_proxy","all_proxy","no_proxy","http_proxy"]:
        for key in (name,name.upper()):
            monkeypatch.delenv(key,raising=False)


def test_https_proxy_precedence_and_exceptions(monkeypatch):
    assert deepseek_proxy() is None
    monkeypatch.setenv("ALL_PROXY","socks5h://localhost:1080")
    assert deepseek_proxy()=="socks5h://localhost:1080"
    monkeypatch.setenv("HTTPS_PROXY","http://localhost:8080")
    assert deepseek_proxy()=="http://localhost:8080"
    monkeypatch.setenv("no_proxy","localhost,.deepseek.com")
    assert deepseek_proxy() is None
    monkeypatch.setenv("no_proxy","example.org")
    monkeypatch.setenv("https_proxy","http://localhost:8081")
    captured={}
    def fake(**kwargs):
        captured.update(kwargs)
    monkeypatch.setattr(httpx,"Client",fake)
    DeepSeek()._http()
    assert captured["proxy"]=="http://localhost:8081" and not captured["follow_redirects"]


def test_probe_uses_rc_without_executing_it(tmp_path,monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY","  ")
    marker=tmp_path/"unsafe"
    (tmp_path/".zshrc").write_text(f"touch {marker}\nexport DEEPSEEK_API_KEY='sk-shell-only' # test\n")
    sent=[]
    def handler(req):
        assert req.method=="GET" and not req.content and str(req.url)=="https://api.deepseek.com/v1/models"
        assert req.headers["Authorization"]=="Bearer sk-shell-only"
        sent.append(req.method)
        return httpx.Response(200,json={"data":[{"id":"deepseek-flash"}]})
    with client(tmp_path,model_factory=lambda *args: DeepSeek(*args, transport=httpx.MockTransport(handler))) as c:
        c.get("/api/state")
        assert not sent
        assert c.post("/api/deepseek/check",headers={"X-LabPilot":"other"}).status_code==403
        result=c.post("/api/deepseek/check")
        assert result.json()==dict(authenticated=True,source="Shell 配置文件",model="deepseek-flash")
        assert sent==["GET"] and not marker.exists() and "sk-shell" not in result.text


@pytest.mark.parametrize("status,hint",[(401,"认证失败"),(402,"余额"),(429,"频繁"),(200,"没有当前模型")])
def test_probe_has_safe_errors(tmp_path,status,hint):
    transport=httpx.MockTransport(lambda req:httpx.Response(status,json={"data":[],"error":"sk-test-credential"}))
    with client(tmp_path,model_factory=lambda *args:DeepSeek(*args,transport=transport)) as c:
        r=c.post("/api/deepseek/check")
        assert r.status_code==502 and hint in r.text
        assert "sk-test-credential" not in r.text


def test_sdk_auth_failure_no_retry_or_echo():
    sent=[]
    def handler(req):
        sent.append(req)
        return httpx.Response(401,json={"error":{"message":"sk-test-credential"}})
    with pytest.raises(HTTPException) as err:
        DeepSeek(transport=httpx.MockTransport(handler))([dict(role="user",content="测试")],[])
    assert len(sent)==1 and "认证失败" in err.value.detail and "sk-test" not in err.value.detail


def test_dns_error_has_specific_hint():
    def handler(req):
        raise httpx.ConnectError("test") from socket.gaierror(socket.EAI_NONAME,"dns")
    with pytest.raises(HTTPException) as err:
        DeepSeek(transport=httpx.MockTransport(handler)).check_connection()
    assert "已读取" in err.value.detail and "DNS" in err.value.detail
