"""Prepare local snapshots from downloaded public PDF text and article bodies."""
from pathlib import Path
import json
import hashlib
import re
from labpilot.parsing import extract
from labpilot.local.sections import headings, paragraph_offsets

BASE=Path(__file__).resolve().parents[2]/"data"/"ecnu"
RAW=BASE/"raw"
OUT=BASE/"policies"


def table_rows(table):
    # Expand HTML rowspans before serializing each personnel category.
    pending={}
    for cells in table[1:]:
        cols=[]
        incoming=iter(cells)
        for i in range(6):
            value,n=pending.pop(i) if i in pending else next(incoming)
            cols.append(value)
            if n>1:
                pending[i]=(value,n-1)
        yield f"科研类经费交通等级（调整后）{cols[0]}，{cols[1]}。火车：{cols[2]}；轮船（不含旅游船）：{cols[3]}；飞机：{cols[4]}；其他交通工具（不含出租小汽车）：{cols[5]}。"


def clean(i,raw,marks=None,paragraphs=None):
    if i==9:
        # Keep the amended wording. Old terms remain in the unmodified article snapshot.
        raw=raw.split("3、关于使用科研类经费")[0]
        raw=re.sub(r"现有(?:规定|要求)：.*?调整为：","调整为：",raw,flags=re.S)
        assert "超过200元" not in raw and "1000元" in raw
        raw+="\n"+"\n".join(table_rows(json.loads((RAW/"transport.json").read_text())))
        raw+="\n以上财务报销制度调整内容自发布之日起实施。学校现行相关制度规定中如有与上述条款不一致之处，以本通知为准。"
    if i==0:
        raw=raw.split("三、业务咨询")[0]
    if i==11:
        raw=raw.split("如有问题请联系")[0]
    if i==12:
        raw=raw.split("感谢您的支持")[0]
    pages=[]
    for page,t in enumerate(raw.split("\f"),1):
        if 1<=i<=6:
            t=re.sub(r"华东师范大学科研信息系统使用手册（科研人员）\s*\d+\s*/\s*\d+","",t)
            if page==1:
                t=""
        if i==7:
            # The dedicated remuneration module was superseded by the 2024 notice.
            if page in (1,4,8,63) or 37<=page<=47:
                t=""
            t=t.split("5、咨询电话")[0]
        if i<=7:
            points=list(paragraph_offsets(t,compact=True))
            titles=headings(t,compact=True,slides=i==7)
            t=re.sub(r"\s+","",t)
            if marks is not None and titles and len(t)>=14:
                marks[str(page)]=titles
            if paragraphs is not None and points and len(t)>=14:
                paragraphs[str(page)]=points
            if len(t)<14: t=""
        else:
            t="\n".join(s.strip() for s in t.splitlines() if s.strip())
        pages.append(t)
    return "\f".join(pages)


def prepare():
    OUT.mkdir(parents=True,exist_ok=True)
    manifest={}
    for item in json.loads((RAW/"sources.json").read_text()):
        i=item["id"]
        if i==8: continue  # 2018 edition is archived only.
        if i==7: item.update(title="财务资源管理系统操作指南（2023年10月）")
        if i<7: item["published"]="2021-04-06"
        source=RAW/f"ecnu-{i}.txt"
        if i<8:
            pdf=source.with_suffix(".pdf")
            raw="\f".join(extract(pdf.name,pdf.read_bytes(),policy=True)[0])+"\f"  # Preserve the archived PDF text terminator.
        else:
            raw=source.read_text()
        out=OUT/(item["title"]+".txt")
        marks={}
        paragraphs={}
        out.write_text(clean(i,raw,marks,paragraphs))
        if i<8:
            item["headings"]=marks
            item["paragraphs"]=paragraphs
        start={9:"2023-11-25",10:"2023-01-01"}.get(i)
        if start:
            out.with_suffix(".txt.json").write_text(json.dumps(dict(policy_id="ECNU-"+str(i),valid_from=start)))
        original=source.with_suffix(".pdf") if i<8 else source
        item["sha256"]=hashlib.sha256(original.read_bytes()).hexdigest()
        item["content_hash"]=hashlib.sha256(out.read_bytes()).hexdigest()
        item["not_before"]=start or item.get("published") or "2023-10-31"
        manifest[out.name]=item
    (OUT/"sources.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2))


if __name__=="__main__": prepare()
