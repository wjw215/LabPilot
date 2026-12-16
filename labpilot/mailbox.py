"""Local attachment intake. No email content or credentials go to a model."""
import imaplib
from contextlib import contextmanager
from dataclasses import dataclass, field
import os
import re
import ssl
from datetime import date, timedelta
from email import policy
from email.parser import BytesParser
from pathlib import Path

from fastapi import HTTPException
from .domain import LIMIT, digest, fields, require
from .parsing import extract

MAIL_LIMIT = 14 * 1024**2


def unpack(raw, automatic=False):
    require(len(raw) <= MAIL_LIMIT, "单封邮件不得超过 14 MB")
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    parts, skipped = [], 0
    for part in msg.walk():
        name = part.get_filename()
        if not name and part.get_content_type() == "application/pdf":
            name = "附件.pdf"
        if not name or part.is_multipart():
            continue
        name = re.sub(r"[^\w.() -]", "_", Path(name).name)[-100:]
        if len(parts) >= 10 or Path(name).suffix.lower() not in (".pdf",".txt",".png",".jpg",".jpeg",".md",".xlsx",".csv"):
            skipped += 1
            continue
        if automatic and not re.search(
            r"发票|订单|付款|支付|凭证|电子票|报销|收据|行程|账单|invoice|receipt|payment|itinerary",
            str(msg.get("Subject",""))+" "+name,re.I
        ):
            skipped += 1
            continue
        if automatic and (part.get_content_disposition()=="inline" or
                          (part.get_content_maintype()=="image" and part.get("Content-ID"))):
            skipped += 1
            continue
        data = part.get_payload(decode=True)
        if not data or len(data) > LIMIT:
            skipped += 1
            continue
        try:
            pages, method = extract(name, data)
        except HTTPException:
            skipped += 1
            continue
        text = "\f".join(pages)
        parts.append((name, data, text, method, fields(name,text)))
    return parts, skipped


FOLDER = "LabPilot"


@dataclass(frozen=True)
class Account:
    host: str
    address: str
    secret: str = field(repr=False)
    port: int = 993


def providers():
    result = {"qq.com":"imap.qq.com", "163.com":"imap.163.com", "126.com":"imap.126.com"}
    # Only the operator can add a campus mail endpoint.
    domain = os.getenv("LAB_CAMPUS_DOMAIN", "").strip().lower()
    host = os.getenv("LAB_CAMPUS_IMAP", "").strip()
    if domain and host:
        result.setdefault(domain, host)
    return result


@contextmanager
def opened(account):
    try:
        with imaplib.IMAP4_SSL(account.host, account.port,
                              ssl_context=ssl.create_default_context(),timeout=15) as client:
            client.login(account.address,account.secret)
            try:
                status, _ = client.select(FOLDER,readonly=True)
            except imaplib.IMAP4.error:
                status = "NO"
            require(status == "OK", "请在邮箱顶层创建 LabPilot 文件夹，并确认有读取权限。", 422)
            validity = client.response("UIDVALIDITY")[1][0]
            require(validity, "无法验证邮箱版本", 502)
            yield client, validity
    except (OSError, imaplib.IMAP4.error, TypeError, IndexError, ValueError, KeyError):
        raise HTTPException(502,"连接失败，请检查 IMAP 服务、邮箱地址和客户端授权码。") from None


def check_account(account):
    with opened(account):
        pass


def checked(response):
    status, parts = response
    require(status == "OK" and parts and parts[0] is not None, "邮箱操作失败，请刷新列表。", 502)
    return parts[0]


def scope_for(uid,account,validity):
    return digest(repr((uid,account.host,account.address,FOLDER,validity)).encode())


def stamp(day):
    month="Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[day.month-1]
    return f"{day.day:02}-{month}-{day.year}"


def preview(storage,uid,account,days=7,offset=0,*,start=None,end=None,subject=""):
    end=end or date.today()
    start=start or end-timedelta(days=days-1)
    require(start<=end<date.max and 0<=offset<=10000,"请核对日期和页码")
    args=["SINCE",stamp(start),"BEFORE",stamp(end+timedelta(days=1))]
    with opened(account) as (client,validity):
        scope=scope_for(uid,account,validity)
        if subject:
            require(subject.isprintable() and len(subject)<=80,"主题关键词无效")
            # uid() does not insert CHARSET like search() does. Send the last argument
            # as an IMAP literal so Chinese keywords and quotes are never command text.
            client.literal=subject.encode("utf-8")
            args=["CHARSET","UTF-8",*args,"SUBJECT"]
        ids=checked(client.uid("SEARCH",*args)).split()
        with storage.connect() as db:
            seen={r[0] for r in db.execute("SELECT mid FROM synced WHERE scope=?",(scope,))}
        pending=[mid for mid in reversed(ids) if mid.isdigit() and mid not in seen]
        messages=[]
        for mid in pending[offset:offset+10]:
            item=checked(client.uid("FETCH",mid,"(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)])"))
            require(isinstance(item,tuple) and isinstance(item[1],bytes),"无法读取邮件标题",502)
            header=BytesParser(policy=policy.default).parsebytes(item[1],headersonly=True)
            sender=str(header.get("From","")).rsplit("@",1)
            messages.append(dict(id=mid.decode(),subject=str(header.get("Subject","无主题"))[:200],
                sender=sender[-1].split(">")[0][:100] if len(sender)==2 else "",date=str(header.get("Date",""))[:64]))
        return dict(messages=messages,scope=scope,more=len(pending)>offset+10,
                    start=start.isoformat(),end=end.isoformat(),subject=subject,offset=offset)


def parts(client,mid):
    """Parse the MIME tree without downloading the message, nested emails or HTML."""
    from imapclient.response_parser import parse_fetch_response
    from email.header import decode_header,make_header
    from urllib.parse import unquote

    def walk(node,prefix=""):
        if isinstance(node[0],list):
            for i,child in enumerate(node[0],1):
                yield from walk(child,prefix+"."+str(i) if prefix else str(i))
            return
        if node[0].upper() not in (b"APPLICATION",b"IMAGE",b"TEXT") or node[1].upper()==b"HTML":
            return
        disp=next((v for v in node[7:] if isinstance(v,tuple) and v and v[0].upper()==b"ATTACHMENT"),None)
        if not disp:
            return
        attrs={}
        for pairs in (node[2],disp[1]):
            if pairs:
                attrs.update({k.upper():v for k,v in zip(pairs[::2],pairs[1::2])})
        raw=attrs.get(b"FILENAME") or attrs.get(b"NAME") or attrs.get(b"FILENAME*")
        if not raw and node[1].upper()==b"PDF":
            raw=b"invoice.pdf"
        if not raw:
            return
        name=str(make_header(decode_header(unquote(raw.decode("utf8","replace").split("''")[-1]))))
        ext=Path(name).suffix.lower()
        if ext not in (".pdf",".png",".jpeg",".jpg",".txt",".md",".xlsx",".csv") or not 0<node[6]<=MAIL_LIMIT:
            return
        yield dict(part=prefix or "1",size=node[6],subject=Path(name).name[:220],
                   encoding=node[5].upper(),ext=ext,mime=(node[0]+b"/"+node[1]).decode("ascii"))
    status,response=client.uid("FETCH",mid,"(UID BODYSTRUCTURE)")
    require(status=="OK","无法读取附件清单，请手动上传",502)
    try:
        return list(walk(parse_fetch_response(response)[int(mid)][b"BODYSTRUCTURE"]))
    except Exception:
        raise HTTPException(502,"邮箱未提供可解析的附件结构，请手动上传") from None


def fetch_part(client,mid,part):
    import base64
    import quopri
    number=part["part"]
    require(re.fullmatch(r"[1-9]\d*(?:\.[1-9]\d*)*",number),"附件编号无效")
    item=checked(client.uid("FETCH",mid,f"(UID BODY.PEEK[{number}]<0.{MAIL_LIMIT+1}>)"))
    require(isinstance(item,tuple) and isinstance(item[1],bytes) and
            re.search(rb"\bUID "+mid+rb"\b",item[0]) and
            b"BODY["+number.encode()+b"]" in item[0].upper() and
            len(item[1])==part["size"],"邮件附件不完整或已更改",409)
    data=item[1]
    encoding=part["encoding"]
    if encoding==b"BASE64":
        data=base64.b64decode(b"".join(data.split()),validate=True)
    elif encoding==b"QUOTED-PRINTABLE":
        data=quopri.decodestring(data)
    else:
        require(encoding in (b"7BIT",b"8BIT",b"BINARY"),"请手动上传此附件")
    require(0<len(data)<=LIMIT,"附件为空或超过8MB")
    return data
