"""Local structured extraction. Never infer an allowance or a reimbursement entitlement."""
import csv
import io
import re
import unicodedata
from datetime import date
from decimal import Decimal
from itertools import combinations

from ..domain import fields, require

KINDS = ("订单","发票","支付","账单","充值","交通票","住宿票","会议通知","行程单","其他")
CATEGORIES = ("设备耗材","API 服务","云算力","差旅")
MONEY = r"\s*[:：]?\s*[￥¥]?\s*([\d,]+(?:\.\d{1,2})?)(?![.\d])"


def amount(value):
    value=value.strip().lstrip("¥￥").strip()
    if "," in value and not re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?",value):
        return None
    value=value.replace(",","")
    if re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?",value):
        return int(Decimal(value)*100)


def consumption_header(key):
    key=unicodedata.normalize("NFKC",key).strip("\ufeff")
    key=re.sub(r"\s+","",key)
    key=re.sub(r"(?:\((?:人民币|CNY|RMB)?(?:元|¥)?\)|/元|/CNY)$","",key,flags=re.I)
    return bool(re.fullmatch(r"(?:实际|本期|现金|当期)?消费(?:金额|额)?|现金实付(?:金额)?|费用金额",key))


def consumption_table(text):
    """Distinguish absent tables from ambiguous tables. Never guess a money column."""
    for delim in ("\t",","):
        if delim not in text:
            continue
        rows=list(csv.reader(io.StringIO(text),delimiter=delim))
        for i,row in enumerate(rows):
            cols=[j for j,key in enumerate(row) if consumption_header(key)]
            if not cols or len(row)<2:
                continue
            if len(cols)!=1:
                return True,None
            j=cols[0]
            values=[]
            for entry in rows[i+1:]:
                if not any(t.strip() for t in entry) or any(t.strip() in ("总计","合计","小计") for t in entry):
                    continue
                value=amount(entry[j]) if j<len(entry) else None
                if value is None or len(entry)>len(row):
                    return True,None
                values.append(value)
            return True,sum(values) if values else None
    return False,None


def table_sum(text):
    return consumption_table(text)[1]


def parse(name,text):
    d=fields(name,text)
    table,total=consumption_table(text)
    label=name+" "+text[:180]
    for kind,pattern in [("会议通知","会议通知|参会邀请"),("行程单","^.*?行程单"),
                         ("住宿票","住宿发票|酒店发票|住宿票|住宿费发票"),
                         ("交通票","火车票|高铁票|机票|铁路电子客票|交通票"),
                         ("发票","发票"),("账单","账单|实际消费|现金消费|消费金额"),
                         ("充值","充值")]:
        if re.search(pattern,label) and not (kind=="发票" and re.search("支付|订单",name) and "发票" not in name):
            d["kind"]=kind
            break
    if table and d["kind"] in ("其他","未分类","充值","订单","支付"):
        d["kind"]="账单"
    if d["kind"] not in KINDS:
        d["kind"]="其他"
    if d["kind"]=="账单":
        d["cents"]=total
        d["periods"]=sorted(set(f"{int(y):04}-{int(m):02}" for y,m in re.findall(
            r"(20\d{2})[年./-](1[012]|0?[1-9])(?:月|(?=\D|$))",text)))[:36]
    for key,pattern in {"账单":"实际消费|现金消费|消费合计|账单金额","充值":"充值金额",
                        "交通票":"票价|实付金额","住宿票":"住宿金额|实付金额"}.items():
        if key==d["kind"] and (key!="账单" or not table):
            matches=re.findall("(?:"+pattern+")"+MONEY,text)
            if len(matches)==1:
                d["cents"]=amount(matches[0])
    if re.search(r"USD|EUR|HKD|JPY|GBP|美元|欧元|港币|日元|英镑|\$",text,re.I):
        d["cents"]=None
    dates=[]
    for y,m,day in re.findall(r"(20\d\d)[年./-](\d{1,2})[月./-](\d{1,2})",text):
        try:
            dates.append(date(int(y),int(m),int(day)).isoformat())
        except ValueError:
            pass
    d["dates"]=(dates if d["kind"]=="住宿票" else list(dict.fromkeys(dates)))[:6]
    return d


def category(text,current="设备耗材"):
    # Explicit category names work offline. Semantic classification belongs to verify.
    labels=[name for name in CATEGORIES if name in text]
    if re.search(r"(?<![a-z0-9])api(?![a-z0-9])",text,re.I) and "API 服务" not in labels:
        labels.append("API 服务")
    if len(labels)==1:
        return labels[0]
    return current


def service_or_trip(docs,cat):
    issues,totals,notes=[],{},[]
    for kind in KINDS:
        group=[d for d in docs if d["kind"]==kind]
        if not group or kind in ("会议通知","行程单"):
            continue
        if any(not d.get("cents") for d in group):
            issues.append("请核对"+kind+"金额")
        else:
            totals[kind]=sum(d["cents"] for d in group)
    if cat=="差旅":
        if not any(d["kind"] in ("会议通知","行程单") for d in docs):
            issues.append("请补充行程单或会议通知")
        tickets=[d for d in docs if d["kind"] in ("交通票","住宿票")]
        if not tickets:
            issues.append("请提供交通票或住宿票")
        if any(d["kind"] in ("发票","账单","充值","其他") for d in docs):
            issues.append("请将差旅票据区分为交通票、住宿票，移除无关材料")
        stay=[]
        for d in tickets:
            dates=d.get("dates",[])
            if d["kind"]=="住宿票" and len(dates)!=2:
                issues.append("住宿票请核对入住、退房两日")
            elif not dates:
                issues.append("交通票缺少日期")
            elif d["kind"]=="住宿票":
                if dates[0]>=dates[1]:
                    issues.append("入住日期应早于退房日期")
                stay.append(dates)
        if any(max(a[0],b[0])<min(a[1],b[1]) for a,b in combinations(stay,2)):
            issues.append("住宿日期重叠，请核对")
        window=next((d["dates"] for d in docs if d["kind"]=="行程单" and len(d.get("dates",[]))==2),None)
        if window and any(t<window[0] or t>window[1] for d in tickets for t in d.get("dates",[])):
            issues.append("票据日期超出行程范围")
        paid=totals.get("交通票",0)+totals.get("住宿票",0)
        if "支付" in totals and totals["支付"]!=paid:
            issues.append("支付与交通、住宿明细不符")
        notes.append("仅汇总交通与住宿票额。出差审批、住宿限额与补贴仍需结合有效制度核实。")
    else:
        for k in ("发票","账单"):
            if k not in totals:
                issues.append("需核对"+k)
        if not ("支付" in totals or "充值" in totals):
            issues.append("请补充支付或充值记录")
        if any(d["kind"] not in ("支付","充值","账单","发票","订单") for d in docs):
            issues.append("请核实其他类型材料的归属")
        merchants={d["merchant"].strip().casefold() for d in docs if d.get("merchant")}
        if len(merchants)>1:
            issues.append("商户名称不同，请核对收款主体")
        orders={d["ref"].strip().casefold() for d in docs if d.get("ref") and d["kind"] in ("订单","账单")}
        if orders and any(d.get("ref") and d["ref"].strip().casefold() not in orders for d in docs):
            issues.append("订单编号不一致，请核对关联")
        billed=[day for d in docs if d["kind"]=="账单" for day in d.get("dates",[])]
        issued=[day for d in docs if d["kind"]=="发票" for day in d.get("dates",[])]
        if billed and issued and max(issued)<min(billed):
            issues.append("开票早于消费期间，请核对账期")
        periods=sorted({m for d in docs if d["kind"]=="账单" for m in d.get("periods",[])})
        if len(periods)>1:
            notes.append("跨月账单 "+ "、".join(periods)+"，请按消费月份核对合并开票范围。")
        paid=totals.get("账单")
        if paid and totals.get("发票") and totals["发票"]!=paid:
            issues.append("发票合计与消费账单不符")
        paid_in=totals.get("充值") or totals.get("支付")
        if paid and paid_in:
            notes.append(f"本组资金记录减消费 ¥{(paid_in-paid)/100:.2f}，不代表账户余额。")
            if paid>paid_in:
                issues.append("消费高于已提供资金记录，请补充期初余额或支付证明")
        if "支付" in totals and "充值" in totals and totals["支付"]!=totals["充值"]:
            issues.append("支付和充值金额不一致，请核对范围")
        notes.append("仅按消费账单汇总，充值和支付不重复加总。请核实账期、代金券和现金实付。")
        if cat=="云算力":
            notes.append("请核对 GPU 实例编号、用量和起止时间。")
    if not paid:
        issues.append("未取得可汇总的金额")
    return dict(issues=list(dict.fromkeys(issues)),totals=totals,paid_cents=paid,
                missing_refs=[],notes=notes,match="需核对" if issues else "已核算")
