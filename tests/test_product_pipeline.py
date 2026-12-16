"""商品召回、精排和多轮指代的回归用例。"""
from contextlib import closing
import asyncio
import json
from labpilot.globex.retrieval_ports import VectorHit
import pytest
from pydantic import ValidationError

from labpilot.local import products as p
from labpilot.local.runtime import Runtime
from labpilot.local.store import Store
from labpilot.local.tools import Products
from local_model_stub import scripted,call,batch


@pytest.fixture
def catalog(tmp_path,monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE",raising=False)
    def row(key,title,*specs):
        return dict(canonical_product_id=key,title=title,skus=[
            dict(sku_id=f"{key}-{i}",currency=currency,price_major=price,spec=spec,stock=stock)
            for i,(price,spec,stock,currency) in enumerate(specs)])
    rows=[
        row("A","无线鼠标",(72,"白色",3,"CNY"),(99,"黑色",4,"CNY"),(29,"黑色",0,"CNY"),(5,"黑色",20,"USD")),
        row("B","静音无线鼠标",(300,"灰色",1,"CNY")),
        row("C","旅行颈枕",(198,"蓝色",1,"CNY")),
        row("D","充电器",(99,"165W",1,"CNY"))]
    for record,category in zip(rows,["数码配件","数码配件","旅行装备","数码配件"]):
        record.update(category=category,ships_to=["CN","JP"])
    rows[0].update(material_tags=["金属"])
    path=tmp_path/"products.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows))
    return path


def test_original_fields_and_no_literal_gate(catalog):
    hits=p.catalog_search(catalog,"静音鼠标",200)
    assert [h["sku"] for h in hits]==["A-0"]
    assert hits.diagnostics["filtered_out"][0]["reason"]=="over_price_cap"
    assert not p.catalog_search(catalog,"鼠标",71.99)
    assert not p.catalog_search(catalog,"鼠标",ship_to="US")
    assert not p.catalog_search(catalog,"鼠标",category="旅行装备")
    assert [h["sku"] for h in p.catalog_search(catalog,"鼠标",excluded_material_tags=["金属"])]==["B-0"]
    assert p.catalog_search(catalog,"65W 充电器")[0]["spec"]=="165W"
    with pytest.raises(ValidationError):
        Products(query="鼠标",required_specs=["静音"])


def test_exact_id_and_converted_price(tmp_path):
    path=tmp_path/"ids.jsonl"
    path.write_text(json.dumps(dict(product_id="P1234",title="测试品",skus=[
        dict(sku_id="P1234-S1",currency="CNY",price_major=2,spec="空",stock=0),
        dict(sku_id="P1234-S2",currency="USD",price_major=10,spec="默认",stock=2),
        dict(sku_id="P1234-S3",currency="CNY",price_major=12,spec="指定",stock=3)])))
    hits=p.catalog_search(path,"P1234",71)
    assert hits.diagnostics["recall_strategy"]=="exact_id_lookup"
    assert hits[0]["sku"]=="P1234-S2" and hits[0]["reference_cents"]==7100
    assert not p.catalog_search(path,"P1234",70.99)
    assert not p.catalog_search(path,"P1234-S1")
    assert p.catalog_search(path,"P1234-S3")[0]["spec"]=="指定"


def test_pure_dense_hit_reranked_without_lexical_overlap(catalog):
    class Embedder:
        async def embed(self,text):
            return [1.]
    class Index:
        async def search_filtered(self,embedding,top_n,*,product_ids):
            assert top_n==32 and set(product_ids)==set("ABCD")
            return [VectorHit("C",.9)]
    class Ranker:
        async def rerank(self,query,documents):
            assert len(documents)==1 and "旅行颈枕" in documents[0]
            return [2.]
    search=p.CatalogSearchUseCase(p.load_catalog(catalog)[0],Embedder(),Index(),Ranker(),hybrid_enabled=True)
    result=asyncio.run(search.execute(p.ProductSearchSpec("飞机上想舒舒服服睡一觉")))
    assert result["recall_strategy"]=="hybrid_rerank"
    assert result["hits"][0]["product_id"]=="C"


def test_keyword_and_bm25_fallback(catalog,monkeypatch):
    for switch,method in [("0","keyword_2gram"),("1","bm25")]:
        monkeypatch.setenv("HYBRID_RECALL_ENABLED",switch)
        hits=p.catalog_search(catalog,"鼠标")
        assert {h["product"] for h in hits}=={"A","B"}
        assert hits.diagnostics["recall_strategy"]==method
        assert not p.catalog_search(catalog,"毫不相关的要求")


def test_default_sku_and_hybrid_dedup(catalog,monkeypatch):
    rows=[json.loads(line) for line in catalog.read_text().splitlines()]
    for i,row in enumerate(rows):
        row["product_id"]=f"P{1000+i}"
    rows[1]["canonical_product_id"]="A"
    catalog.write_text("\n".join(json.dumps(row) for row in rows))
    monkeypatch.setenv("HYBRID_RECALL_ENABLED","0")
    assert len(p.catalog_search(catalog,"鼠标"))==2
    monkeypatch.setenv("HYBRID_RECALL_ENABLED","1")
    assert [hit["sku"] for hit in p.catalog_search(catalog,"鼠标")]==["A-0"]


def test_parallel_and_serial_apply_the_same_constraints(catalog,tmp_path):
    with closing(Store(tmp_path,interactive=False)) as store:
        search=call("products",query="鼠标",category="数码配件",required_material_tags=["金属"],max_yuan=100)
        for action in (search,batch(search,call("policy",query="设备采购"))):
            rt=Runtime(store,0,catalog=catalog,model=scripted(action,"已检查"))
            rt.turn("100元以内的金属鼠标")
            assert [item["sku"] for item in rt.inspect()["candidates"]]==["A-0"]
            assert rt.projected()["product_search"]["required_material_tags"]==["金属"]


def test_mention_is_not_selection_and_does_not_replace_previous_choice(catalog,tmp_path):
    with closing(Store(tmp_path,interactive=False)) as store:
        rt=Runtime(store,0,catalog=catalog,model=scripted(call("products",query="鼠标"),"两个选择"))
        rt.turn("鼠标")
        first,second=rt.inspect()["candidates"]
        rt.model=scripted(call("select",sku=first["sku"]),"已选")
        rt.turn("我选第一款")
        def consider(messages,tools):
            ctx=json.loads(messages[-1]["content"])["context"]
            assert ctx["selected"]==first and ctx["referenced_product"]==second
            return "可以再看看"
        rt.model=scripted(consider)
        rt.turn("第二款有点贵，先不选它")
        assert rt.state["selected"]==first and not rt.state.get("reported_purchase")
        assert "referenced_product" not in rt.projected()
        rt.model=scripted(call("select",sku=second["sku"]),"已选")
        rt.turn("还是选第二款")
        assert rt.state["selected"]==second
