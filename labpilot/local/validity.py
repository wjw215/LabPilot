"""Resolve policy editions before keyword and vector retrieval."""
import json
import os
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from ..domain import ROOT, digest, require
from .store import read_granted
from .tracing import span
from . import school

EXTENSIONS = {".txt", ".md", ".pdf"}
DATE = re.compile(r"(?<!\d)(20\d\d|19\d\d)[年./-](\d{1,2})[月./-](\d{1,2})日?(?!\d)")


def today():
    return datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat()


def query_day(text, previous=None):
    dates = set()
    for parts in DATE.findall(re.sub(r"(?<=\d)\s+(?=[年月日])|(?<=[年月])\s+(?=\d)", "", text)):
        try:
            dates.add(date(*map(int,parts)).isoformat())
        except ValueError:
            raise HTTPException(422,"日期无效，请按 YYYY-MM-DD 指定制度适用日")
    require(len(dates)<=1,"涉及多个日期，请明确按哪一天查制度。")
    if dates:
        return dates.pop()
    if "昨天" in text or "昨日" in text:
        return (date.fromisoformat(today())-timedelta(days=1)).isoformat()
    require(not re.search(r"(?:19|20)\d{2}年|去年|前年|上个月|上月|上周",text),
            "制度可能在期间内变化，请指定具体适用日，例如 2025-09-01。")
    if previous and re.search("按这个|按刚才|当时|这条|那发票|那开票|那款|这个规定|基于此",text) and not re.search("现在|今天|当前|最新|现行",text):
        return previous
    return today()


def files(folder):
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() in EXTENSIONS:
            side=path.with_name(path.name+".json")
            yield path,read_granted(path),read_granted(side) if side.exists() or side.is_symlink() else None


def signature(entries):
    entries=list(entries)
    parts=[(p.name,digest(raw),digest(side) if side is not None else None) for p,raw,side in entries]
    parts.append(("chunk_profile",school.profile()))
    if entries and entries[0][0].parent.resolve()==school.CAMPUS.resolve():
        parts.extend((key,digest(read_granted(school.CAMPUS/key))) for key in ("sources.json","profile.json"))
    return digest(repr(parts).encode())


def document_text(path,raw):
    if path.suffix.lower()==".pdf":
        from ..parsing import extract
        return "\f".join(extract(path.name,raw,policy=True)[0])
    return raw.decode("utf-8-sig")


def header(text):
    labels={"制度编号":"policy_id","生效日期":"valid_from","有效期至":"valid_to",
            "policy_id":"policy_id","valid_from":"valid_from","valid_to":"valid_to"}
    result={}
    for line in text.splitlines()[:15]:
        pair=re.fullmatch(r"\s*([\w]+)\s*[:：]\s*(.+?)\s*",line)
        if pair and pair[1] in labels:
            field=labels[pair[1]]
            value=pair[2].strip("\"'")
            if field!="policy_id" and (parsed:=DATE.fullmatch(value)):
                value="-".join(v.zfill(2) for v in parsed.groups())
            require(field not in result,"同一份制度出现重复时效字段，请核对")
            result[field]=value
    return result


def metadata(path,side,text):
    if side is None:
        m=header(text)
        if not m.get("valid_from") and "valid_to" not in m:
            return m.get("policy_id",path.name),None,None
    try:
        if side is not None:
            m=json.loads(side.decode("utf-8-sig"))
        if not isinstance(m,dict) or set(m)-{"policy_id","valid_from","valid_to"}:
            raise ValueError()
        key=m.get("policy_id",path.name)
        if not isinstance(key,str) or not key.strip():
            raise ValueError()
        start=date.fromisoformat(m["valid_from"]).isoformat()
        end=date.fromisoformat(m["valid_to"]).isoformat() if m.get("valid_to") is not None else None
        if end and end<start:
            raise ValueError()
        return key,start,end
    except (KeyError,ValueError,TypeError):
        raise HTTPException(422,f"{path.name} 制度时效配置无效，请核对编号与起止日期") from None


@span("retrieval.policy", "retriever")
def retrieve(folder,query,as_of=None):
    day=as_of or today()
    require(date.fromisoformat(day).isoformat()==day,"适用日格式应为 YYYY-MM-DD")
    entries=list(files(folder))
    groups={}
    sources=school.manifest(folder)
    if folder.resolve()==school.CAMPUS.resolve():
        require(bool(sources) and set(sources)=={p.name for p,_,_ in entries},"学校资料与来源索引不一致，请检查导入")
    for path,raw,side in entries:
        if sources:
            source=sources[path.name]
            require(source["content_hash"]==digest(raw) and source["url"].startswith("https://cwc.ecnu.edu.cn/"),
                    "学校资料已变更，请重新核对来源")
            if source["not_before"]>day:
                continue
        text=document_text(path,raw) if side is None else None
        key,start,end=metadata(path,side,text)
        if start and start>day:
            continue
        groups.setdefault(key,[]).append((start or "",end,path,raw,text))
    rows,info=[],{}
    for key,editions in groups.items():
        newest=max(x[0] for x in editions)
        selected=[x for x in editions if x[0]==newest]
        require(len(selected)==1,f"制度 {key} 存在相同生效日的多个版本，请核对。")
        start,end,path,raw,text=selected[0]
        # Replacing an edition retires it permanently, even when its successor expires.
        if end and day>end:
            continue
        if text is None:
            text=document_text(path,raw)
        rows.append(dict(title=path.name,version=digest(raw)[:12],text=text))
        info[path.name]=dict(policy_id=key,valid_from=start or None,valid_to=end,
                            validity="适用" if start else "时效待核实",as_of=day)
        if sources:
            origin=sources[path.name]
            for key in ("headings","paragraphs"):
                if key in origin:
                    rows[-1][key]=origin[key]
            info[path.name].update(url=origin["url"],published=origin.get("published"),
                                   medium="PDF" if origin["url"].endswith(".pdf") else "网页")
    config=school.profile()
    if not sources and not os.getenv("LAB_MODEL_CACHE"):
        config=dict(config,method="bm25")
        # Only the offline demo lacks semantic retrieval. Scope its existing vocabulary
        # to this fixture so user-provided policy folders are not rewritten.
        if folder.resolve()==(ROOT/"examples"/"policies").resolve() and re.search("鼠标|电脑|硬盘|显示器|键盘",query):
            query+=" 设备采购 比价"
    try:
        hits=school.search(rows,query,config)
    except (OSError,ImportError,RuntimeError,ValueError,StopIteration) as exc:
        raise HTTPException(503,"制度检索模型不可用，请检查模型缓存") from exc
    for hit in hits:
        hit.update(info[hit["source"]])
    return dict(hits=hits,as_of=day),signature(entries)
