"""Use a disposable Redis on a private socket when LAB_TEST_REDIS_BIN is set."""
import os
import subprocess
import tempfile
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from labpilot.server.accounts import Accounts
from labpilot.server.app import build
from labpilot.server.leases import Limits
from local_model_stub import scripted
from test_local_web import send
from test_server import HOST, PASSWORD, login


@pytest.fixture
def cache():
    binary=os.getenv("LAB_TEST_REDIS_BIN")
    if not binary:
        import fakeredis
        with fakeredis.FakeRedis() as client:
            yield client
        return
    import redis
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        path=Path(folder)/"test.sock"
        process=subprocess.Popen([binary,"--port","0","--dir",folder,"--unixsocket",str(path),
                                  "--unixsocketperm","700","--save","","--appendonly","no"],
                                 stdout=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if path.exists() or process.poll() is not None:
                    break
                time.sleep(.02)
            assert path.exists(), "Redis 未创建临时套接字"
            with redis.Redis(unix_socket_path=str(path),socket_timeout=1) as client:
                assert client.ping()
                yield client
        finally:
            process.terminate()
            process.wait(timeout=5)


def test_renew_switch_quota_and_release(cache):
    first=Limits(total=2,per_user=1,redis=cache,ttl_ms=600)
    second=Limits(total=2,per_user=1,redis=cache,ttl_ms=600)
    with first.claim("alice",1) as running:
        running.reserve(2)
        time.sleep(.85)
        running.check()
        for case,code in [(1,409),(2,409),(3,429)]:
            with pytest.raises(HTTPException) as e:
                second.claim("alice",case)
            assert e.value.status_code==code
        with second.claim("bob",1):
            with pytest.raises(HTTPException) as e:
                first.claim("charlie",1)
            assert e.value.status_code==429
    with second.claim("alice",1) as recovered:
        recovered.verify()
    assert not cache.keys("labpilot:*")


def test_stale_owner_cannot_renew_or_release_new_claim(cache):
    limits=Limits(redis=cache)
    with limits.claim("a",1) as old:
        key=old.keys[0]
        cache.delete(key)
        with limits.claim("a",1) as new:
            with pytest.raises(HTTPException) as e:
                old.verify()
            assert e.value.status_code==409
            old.close()
            new.verify()
            assert cache.get(key)==new.owner.encode()


def test_redis_outage_never_falls_back():
    class Offline:
        def eval(self,*args):
            raise ConnectionError("sensitive connection parameters")
    with pytest.raises(HTTPException) as e:
        Limits(redis=Offline()).claim("alice",1)
    assert e.value.status_code==503 and "sensitive" not in e.value.detail


def test_lost_lease_blocks_final_write(tmp_path,cache):
    Accounts(tmp_path).manage("add-user","alice",PASSWORD)
    def lose(*_):
        key,=cache.keys("labpilot:*:case:1:0")
        cache.set(key,"replacement",px=30000)
        return "旧执行者的回答"
    app=build(tmp_path,HOST,limits=Limits(redis=cache),model_factory=lambda *_:scripted(lose))
    with TestClient(app,base_url=HOST) as c:
        login(c)
        result=send(c,c.post("/api/new").json(),"帮我看看键盘")
        assert result["kind"]=="error" and "租约" in result["value"]
        state=c.get("/api/state").json()
        assert state["pending"]=="帮我看看键盘" and not state["messages"]
        assert cache.get(cache.keys("labpilot:*:case:1:0")[0])==b"replacement"
