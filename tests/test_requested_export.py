"""No real accounts. The chat action and manual download share one verified artifact."""
import io
import json
from contextlib import closing
from zipfile import ZipFile

from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from local_model_stub import call, scripted
from test_local_web import client, send, approve

REQUEST = "帮我导出这笔报销材料"
FILES = [(kind+".txt", f"{kind}\n订单号: MOCK-01\n金额: 29.50") for kind in ("订单", "发票", "支付")]


def test_chat_export_is_explicit_repeatable_and_persistent(tmp_path):
    model = scripted(call("verify"), "核验通过", call("verify"), "可以导出",
                     call("package", request=REQUEST), "已导出", call("package", request=REQUEST), "已导出")
    with client(tmp_path, model_factory=lambda *_: model) as c:
        state = c.get("/api/state").json()
        state = send(c, state, "只核验材料", FILES)["value"]
        assert not state["report"]["issues"] and not state["package_ready"]
        state=approve(c,state)
        state = send(c, state, "可以导出吗？先别导出")["value"]
        assert not state.get("download_package") and not list(tmp_path.glob("case-*"))
        state = send(c, state, REQUEST)["value"]
        assert state["download_package"] and state["package_ready"]
        path, = tmp_path.glob("case-*/*.zip")
        original = path.read_bytes()
        with ZipFile(io.BytesIO(original)) as bundle:
            assert bundle.testzip() is None
            assert json.loads(bundle.read("清单.json"))["cents"] == 2950
            assert "报销明细.xlsx" in bundle.namelist()
            assert all(any(name.startswith(kind+"/") for name in bundle.namelist())
                       for kind in ("订单","支付","发票"))
        restored = c.get("/api/state").json()
        assert restored["package_ready"] and "download_package" not in restored
        assert str(tmp_path) not in json.dumps(restored)
        state = send(c, restored, REQUEST)["value"]
        assert state["download_package"]
        assert c.post("/api/export/1",params={"rev":state["rev"]}).content == original
        assert list(tmp_path.glob("case-*/*.zip")) == [path]
        key = state["docs"][0]["id"]
        edited = c.post("/api/change/1",json=dict(rev=state["rev"],action="edit",key=key,
                        kind="订单",cents=2950,ref="MOCK-01",merchant="示例商户")).json()
        assert not edited["package_ready"] and not edited["report"]["issues"]
        assert len(list(tmp_path.glob("case-*"))) == 1
        assert c.post("/api/export/1",params={"rev":state["rev"]}).status_code == 409
        new = c.post("/api/export/1",params={"rev":edited["rev"]})
        with ZipFile(io.BytesIO(new.content)) as bundle:
            assert "示例商户" in bundle.read("清单.json").decode()
        assert len(list(tmp_path.glob("case-*"))) == 2


def test_same_turn_request_and_repeat_identify_reused_package(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as store:
        rt = Runtime(store, 0, model=scripted(call("package", request=REQUEST), "已就绪",
                     call("package", request="再导出一次"), "复用原包", call("verify"), "已核对"))
        rt.turn(REQUEST, rawfiles=[(n,b.encode()) for n,b in FILES])
        original = rt.package_path
        assert original.is_file() and rt.cards[-1][1]["reused"] is False
        rt.turn("再导出一次")
        assert rt.package_path == original and rt.cards[-1][1]["reused"] is True
        rt.turn("再核对一次，不要导出")
        assert rt.package_path is None


def test_missing_files_or_fabricated_request_do_not_export(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as store:
        rt = Runtime(store, 0, model=scripted(call("package",request=REQUEST),"材料不足",
                                             call("package",request=REQUEST),"未导出"))
        rt.turn(REQUEST, rawfiles=[(n,b.encode()) for n,b in FILES[:2]])
        assert rt.cards[0][1]["issues"] and not rt.cards[0][1]["exported"]
        rt.turn("补交支付凭证",rawfiles=[(FILES[2][0],FILES[2][1].encode())])
        assert not rt.report()["issues"]
        assert not any(e.get("ok") for e in rt.events if e.get("tool")=="package")
        assert not list(tmp_path.glob("case-*"))


def test_damaged_cached_zip_is_never_served(tmp_path):
    with client(tmp_path, model_factory=lambda *_: scripted("已核验")) as c:
        state = send(c,c.get("/api/state").json(),"核验",FILES)["value"]
        state=approve(c,state)
        params = dict(rev=state["rev"])
        assert c.post("/api/export/1",params=params).status_code == 200
        path, = tmp_path.glob("case-*/*.zip")
        path.write_bytes(b"invalid")
        assert not c.get("/api/state").json()["package_ready"]
        with ZipFile(io.BytesIO(c.post("/api/export/1",params=params).content)) as z:
            assert not z.testzip()
        assert path.read_bytes() == b"invalid"
