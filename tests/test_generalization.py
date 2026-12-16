from contextlib import closing

import pytest
from fastapi import HTTPException
from labpilot.domain import fields
from labpilot.local import school, expenses
from labpilot.local.answer_guard import violations
from labpilot.local.runtime import Runtime, ordinal
from labpilot.local.store import Store
from labpilot.local.tools import Products
from evals.school.prepare import clean
from evals import suites
from local_model_stub import scripted, call


def test_natural_paragraphs_pack_without_cutting_next_one():
    text="甲"*45+"。\n"+"乙"*30+"。\n"+"丙"*49+"。"
    row=dict(title="说明",version="1",text=text)
    parts=school.parts_for([row],dict(school.profile(),size=90,overlap=12))
    assert [p["text"] for p in parts]==[text[:79],text[79:]]
    assert parts[1]["offset"]==79


def test_compact_pdf_preserves_breaks_but_not_line_wrap():
    points={}
    text=clean(0,"第一段的排版\n换行不切开。\n第二段内容还在继续。",{},points)
    assert points=={"1":[len("第一段的排版换行不切开。")]}
    assert "\n" not in text
    row=dict(title="说明",version="1",text=text,paragraphs=points)
    parts=school.parts_for([row],dict(school.profile(),size=16,overlap=3))
    assert len(parts)==2 and parts[1]["text"].startswith("第二段")


def test_no_boundaries_still_cover_entire_document():
    text="长"*400
    parts=school.parts_for([dict(title="说明",version=1,text=text)],school.profile())
    assert [p["offset"] for p in parts]==[0,288]
    assert parts[-1]["offset"]+len(parts[-1]["text"])==400


@pytest.mark.parametrize("name",["实际消费","本期消费","消费金额（人民币）","费用金额/元","现金实付 (CNY)"])
def test_sheet_layout(name):
    body="说明\n"*11+"日期,"+name+"\n1,10.13\n2,3.20\n总计,13.33"
    doc=expenses.parse("明细.csv",body)
    assert (doc["kind"],doc["cents"])==("账单",1333)


def test_do_not_guess_money():
    for text in ["消费金额,实际消费\n10,9","日期,消费金额\n1,10,30","日期,消费金额\n1,未知","日期,本期消费(美元)\n1,5"]:
        assert expenses.parse("账单.csv",text)["cents"] is None
    assert fields("发票.pdf","价税合计 123.00\n价税合计 432.00")["cents"] is None
    assert expenses.category("Capital","差旅")=="差旅"


def test_invoice_combined_amount_and_number():
    row=fields("发票.pdf","发票号码：00123456\n税额：￥1.32\n价税合计（大写）叁拾元整（小写）￥30.00")
    assert row["number"]=="00123456" and row["cents"]==3000


def test_category_user_precedence_and_scope(tmp_path):
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,0,model=scripted(call("verify",category="云算力"),"已核验"))
        rt.turn("按小时租显卡",rawfiles=[("账单.txt","账单 实际消费: 12".encode())])
        assert rt.state["category"]=="云算力"
        restored=Runtime(db,rt.id)
        with pytest.raises(HTTPException):
            restored.invoke("verify",{"category":"差旅"})
        assert restored.state["category"]=="云算力"
        other=Runtime(db,0,model=scripted("收到"))
        other.turn("登记",expense_type="差旅")
        other.state["agent"]="报销"
        with pytest.raises(HTTPException):
            other.invoke("verify",{"category":"云算力"})


def test_display_index_and_conflicts(tmp_path):
    assert ordinal("选2号")==ordinal("第二种")==2
    assert ordinal("6月2号开票") is None
    with closing(Store(tmp_path,interactive=False)) as db:
        rt=Runtime(db,0)
        items=[dict(sku=k,title=k,reference_cents=2000) for k in ("L1","L2")]
        rt.state.update(agent="采购",display=db.snapshot(rt.id,items),pending="靠后的那个")
        assert rt.invoke("select",{"position":2})["sku"]=="L2"
        for args in ({"position":3},{"position":1,"sku":"L2"},{}):
            with pytest.raises(HTTPException):
                rt.invoke("select",args)
        assert rt.state["selected"]["sku"]=="L2"


def test_guard_distinguishes_price_from_budget():
    cards=[("products",dict(items=[dict(title="镜头",sku="LP-12",reference_cents=87500)]))]
    assert violations("第一款价格87.5元",cards)[0]
    assert violations("镜头价格87.50元，预算875元。",cards)[0]
    assert not violations("镜头报价875元，预算900元。",cards)[0]
    assert not violations("镜头预算900元。",cards)[0]


def test_transfer_uses_no_input_category_or_prompt_examples():
    from labpilot.local.orchestration import system_prompt
    for row in suites.inputs("transfer"):
        assert "category" not in row
        assert not any(t in system_prompt("采购") for t in row["turns"])
    assert Products(query="旅行").category is None


def test_invoice_position_reconstruction_without_personal_data():
    from labpilot.invoice_layout import invoice_rows
    fragments=[
        (40,320,"发票号码："),(20,216,"价税合计（大写） （小写）"),
        (30,280,"名称："),(265,280,"名称："),(18,285,"购"),(251,285,"销"),
        (110,320.5,"000009901234"),(55,280,"示例单位"),(298,281,"示例服务商"),
        (20,234,"合 计"),(288,235,"¥100.00"),(355,235,"¥6.00"),
        (160,217,"壹佰零陆圆整"),(340,217,"¥"),(348,216,"106.00")]
    raw="\n".join(t for _,_,t in fragments)
    assert fields("票.pdf",raw)["number"]==""
    d=expenses.parse("票.pdf",invoice_rows(fragments,raw))
    assert (d["number"],d["cents"],d["merchant"])==("000009901234",10600,"示例服务商")
    assert invoice_rows(fragments,"普通报告")=="普通报告"


def test_zero_night_uses_both_interval_endpoints():
    doc=expenses.parse("住宿票.txt","住宿金额: 42 2026-06-08 2026-06-08")
    assert len(doc["dates"])==2
    assert any("早于" in s for s in expenses.service_or_trip([doc],"差旅")["issues"])
