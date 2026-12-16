from pathlib import Path
import hashlib
import json

import pytest
from fastapi import HTTPException

from labpilot.local import school,validity
from evals.school.bench import score
from evals.school.prepare import clean


def test_windows_cover_offsets_and_never_cross_pages():
    text="报销凭证要齐全。"+"材料"*60+"。\n"+"一"*34+"。最后一段"
    for structured in (True,False):
        chunks=list(school.windows(text,45,9,structured))
        assert all(text[i:i+len(s)]==s and len(s)<=45 for i,s in chunks)
        assert all(i+len(t)-9==j for (i,t),(j,_) in zip(chunks,chunks[1:]))
        assert chunks[-1][0]+len(chunks[-1][1])==len(text)
    docs=[dict(title="示例",text="第一页\f\f第三页",version="test")]
    assert [h["page"] for h in school.chunks(docs,96,19,True)]==[1,3]
    with pytest.raises(ValueError): list(school.windows(text,30,30,False))


def test_exact_gold_span_and_page():
    q=dict(gold=[("A",1,"交通票"),("A",2,"发票")])
    hit=dict(source="A",page=1,text="交通票和发票")
    s=score([hit,hit],q)
    assert s["recall3"]==.5 and s["full3"]==0
    assert score([hit,dict(hit,page=2)],q)["full3"]==1


def test_real_and_demo_separate_and_manifest_fails_closed(tmp_path,monkeypatch):
    monkeypatch.setattr(school,"CAMPUS",tmp_path)
    entry=tmp_path/"学校资料.txt"
    entry.write_text("项目申报\f报销申请流程")
    metadata=dict(not_before="2025-03-05",url="https://cwc.ecnu.edu.cn/test.pdf",
                  content_hash=hashlib.sha256(entry.read_bytes()).hexdigest())
    (tmp_path/"sources.json").write_text(json.dumps({entry.name:metadata}))
    (tmp_path/"profile.json").write_text(json.dumps(dict(school.DEFAULT,method="bm25")))
    assert school.default_folder(Path("demo"))==tmp_path
    assert not validity.retrieve(tmp_path,"报销","2025-03-04")[0]["hits"]
    row=validity.retrieve(tmp_path,"报销","2025-03-05")[0]['hits'][0]
    assert row["url"]==metadata["url"] and row["page"]==2 and row["validity"]=="时效待核实"
    entry.write_text("报销资料变动")
    with pytest.raises(HTTPException): validity.retrieve(tmp_path,"报销","2025-03-06")


def test_campus_sources_and_dates():
    if not (school.CAMPUS/"sources.json").is_file(): pytest.skip("本机未安装学校文档")
    from evals.school.bench import data
    rows,questions=data()
    assert len(rows)==12 and len(questions)==40
    assert all("2018" not in row["title"] for row in rows)
    notice=next(r["text"] for r in rows if "优化和简化" in r["title"])
    assert "超过200元" not in notice and "1000元" in notice and "专业技术职务二级" in notice
    assert all(len(x["text"])<=360 for x in school.chunks(rows,360,72,True))


def test_campus_search_stops_and_returns_evidence_gap(tmp_path,monkeypatch):
    from contextlib import closing
    from labpilot.local.store import Store
    from labpilot.local.runtime import Runtime
    from local_model_stub import scripted,call
    if not (school.CAMPUS/"sources.json").is_file(): pytest.skip("本机未安装学校文档")
    monkeypatch.setattr(school,"search",lambda rows,query,config:[])
    def answer(messages,tools):
        names=[t["function"]["name"] for t in tools]
        assert "policy" not in names and "recall" not in names
        assert "products" in names
        return {"content":"资料未覆盖，建议向财务处核实"}
    with closing(Store(tmp_path,interactive=False)) as store:
        rt=Runtime(store,0,model=scripted(call("policy",query="服务器"),call("policy",query="云服务费"),answer),
                   policy_dir=school.CAMPUS)
        assert "资料未覆盖" in rt.turn("云服务器一个月能报多少？")
        assert rt.school_reads==2


def test_dense_does_not_require_literal_match(monkeypatch):
    import numpy as np
    def forbidden(*args):
        pytest.fail("pure dense must not call BM25")
    monkeypatch.setattr(school,"sparse",forbidden)
    monkeypatch.setenv("LAB_MODEL_CACHE","demo")
    monkeypatch.setattr(school,"matrix",lambda *args:np.array([[1.,0.]]))
    monkeypatch.setattr(school,"embed",lambda *args,**kwargs:np.array([[1.,0.]]))
    results=school.search([dict(title="样例",text="报销流程",version="abc")],"费用",dict(school.DEFAULT,method="dense"))
    assert results[0]["source"]=="样例"


def test_continuation_is_adjacent_and_from_same_document():
    def part(name,page,text):
        return dict(source=name,page=page,offset=0,text=text)
    parts=[part("指南",10,"申请流程•第二步"),part("别的文档",9,"申请流程•第一步"),
           part("指南",12,"申请流程•末页"),part("指南",9,"申请流程•第一步")]
    assert school.expand_slides(parts,[0,2,1,3])==[0,3,2,1]
    assert school.expand_slides(parts,[0,1])==[0,3,1]


def test_campus_real_cached_retrieval():
    import os
    if not (school.CAMPUS/"profile.json").exists() or not os.getenv("LAB_MODEL_CACHE"):
        pytest.skip("需学校资料和本地模型")
    result,stamp=validity.retrieve(school.CAMPUS,"设备报销在哪里申请，需要重复预约吗？","2026-12-15")
    assert any({9,10} <= set(x["pages"]) for x in result["hits"])
    assert stamp and all(x["url"].startswith("https://cwc.ecnu.edu.cn/") for x in result["hits"])
    prior,_=validity.retrieve(school.CAMPUS,"支付记录","2023-11-24")
    assert all("优化和简化" not in x["source"] for x in prior["hits"])


def test_heading_chunks_keep_subsections_and_page_provenance():
    row=dict(title="制度",version="v",text="# 材料\n订单原件\f还需付款凭证\n## 发票\n价税合计")
    parts=school.parts_for([row],dict(school.DEFAULT,chunking="heading"))
    assert [h["heading"] for h in parts]==["# 材料","## 发票"]
    assert parts[0]["pages"]==[1,2] and parts[1]["pages"]==[2]
    assert "价税合计" not in parts[0]["text"]
    assert score(parts,dict(gold=[("制度",1,"付款凭证")]))["recall3"]==0
    assert score(parts,dict(gold=[("制度",2,"付款凭证")]))["recall1"]==1


def test_real_heading_source_roundtrip():
    from evals.school.bench import data
    if not (school.CAMPUS/"sources.json").exists():
        pytest.skip("学校资料未安装")
    docs,_=data()
    sources={row["title"]:row["text"].split("\f") for row in docs}
    parts=school.parts_for(docs,school.profile())
    assert any(h["pages"]==[9,10] and "对于设备报销" in h["heading"] for h in parts)
    for hit in parts:
        assert 0<len(hit["text"])<=360
        for span in hit["spans"]:
            page=sources[hit["source"]][span["page"]-1]
            chunk=hit["text"][span["start"]:span["end"]]
            assert page[span["offset"]:span["offset"]+len(chunk)]==chunk


def test_unified_demo_sections_and_long_windows(monkeypatch):
    from labpilot.local.runtime import DEMO
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    hits=validity.retrieve(DEMO,"代金券","2026-01-15")[0]['hits']
    assert any(h["heading"]=="第三条" and "现金实付" in h["text"] for h in hits)
    row=dict(title="长制度",version="v",text="第一章 申请\n"+"资料。"*280+"\n第二章 复核\n不予通过")
    parts=school.parts_for([row],school.profile())
    assert parts[0]["offset"]+len(parts[0]["text"])-parts[1]["offset"]==72
    assert all("复核" not in h["text"] for h in parts[:-1])
    assert parts[-1]["heading"]=="第二章 复核"
