"""Local-only previews. The LLM receives counts, never names, subjects or paths."""
import secrets
import re
from datetime import date, timedelta
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .. import mailbox
from ..domain import LIMIT, require
from .store import read_granted


class AuthorizedFiles(list):
    """Only the local IMAP client supplies message IDs, never user filenames."""
    def __init__(self, task):
        super().__init__()
        self.task = task
        self.mail_keys = []


class Resources:
    def __init__(self, directory=None):
        self.directory=directory
        self.account=None
        self.until=0
        self.lock=threading.RLock()
        self.tickets={}
        self.timer=None

    def disconnect(self):
        with self.lock:
            self.account=None
            self.tickets.clear()
            if self.timer:
                self.timer.cancel()

    def connect(self,address,secret):
        host=mailbox.providers().get(address.rsplit("@",1)[-1].lower())
        require(host and address.isascii() and address.isprintable() and "@" in address and
                secret.isascii() and secret.isprintable() and secret.strip(),"请核对邮箱与授权码")
        account=mailbox.Account(host,address,secret)
        mailbox.check_account(account)
        with self.lock:
            self.disconnect()
            self.account=account
            self.until=time.monotonic()+1800
            self.timer=threading.Timer(1800,self.disconnect)
            self.timer.daemon=True
            self.timer.start()

    def grant(self,task,kind,data):
        key=secrets.token_urlsafe()
        with self.lock:
            now=time.monotonic()
            self.tickets={k:v for k,v in self.tickets.items() if v[0]>now and v[1:3]!=(task,kind)}
            self.tickets[key]=(now+600,task,kind,data)
        return key

    def preview(self,rt,kind,query=""):
        if kind=="files":
            folder=self.directory
            if not folder:
                return {"setup":True}
            paths={}
            for p in folder.iterdir():
                if p.is_symlink() or not p.is_file() or p.name.startswith("."):
                    continue
                if p.suffix.lower() not in (".txt",".md",".png",".jpg",".jpeg",".pdf",".xlsx",".csv",".eml"):
                    continue
                if query and query.strip().casefold() not in p.name.casefold():
                    continue
                stat=p.stat()
                if 0<stat.st_size<=LIMIT:
                    paths[str(len(paths))]=(p,stat.st_ino,stat.st_mtime_ns)
                if len(paths)>=50:
                    break
            return dict(token=self.grant(rt.id,kind,paths),items=[dict(id=i,subject=p.name) for i,(p,*_) in paths.items()])
        # Only explicit user input (or the date picker) may widen the window.
        text=rt.state.get("pending","")
        last=date.today()
        start=last-timedelta(days=6)
        dates=[date(int(y),int(m),int(d)).isoformat() for y,m,d in re.findall(
            r"(?<!\d)(20\d\d)[年./-](\d{1,2})[月./-](\d{1,2})日?(?!\d)",text)]
        if dates:
            start=date.fromisoformat(dates[0])
            last=date.fromisoformat(dates[1]) if len(dates)>1 else start
        elif "昨天" in text:
            last-=timedelta(days=1)
            start=last
        elif "今天" in text:
            start=last
        elif "本月" in text or "这个月" in text:
            start=last.replace(day=1)
        elif "上个月" in text or "上月" in text:
            last=last.replace(day=1)-timedelta(days=1)
            start=last.replace(day=1)
        elif "上周" in text or "上星期" in text:
            last-=timedelta(days=last.weekday()+1)
            start=last-timedelta(days=6)
        elif days:=re.search(r"(?:最近|过去|近)\s*(\d{1,3})\s*天",text):
            start=last-timedelta(days=int(days[1])-1)
        keyword=re.search(r"主题(?:包含|为|含有|含|是)?[：: ]*[「“\"]([^」”\"]{1,80})[」”\"]",text)
        return self.search(rt,start,last,keyword[1] if keyword else "")

    def search(self,rt,start,end,subject="",offset=0):
        account=self.account
        if not account or time.monotonic()>=self.until:
            return {"setup":True}
        class Ledger:
            @contextmanager
            def connect(self):
                yield rt.store.db
        page=mailbox.preview(Ledger(),"local",account,start=start,end=end,subject=subject,offset=offset)
        bound=(rt.session_id,rt.id,rt.focus_version)
        with self.lock:
            require(account is self.account,"邮箱已断开",409)
            ticket=(page.pop("scope"),{m["id"] for m in page["messages"]})
            return dict(token=self.grant(bound,"headers",ticket),items=page.pop("messages"),**page)

    def consume(self,bound,token,ids,stage):
        with self.lock:
            grant=self.tickets.pop(token,None)
            require(grant and grant[0]>time.monotonic() and grant[1]==bound and grant[2]==stage,
                    "预览已过期或对话已切换，请重新查询",409)
            scope,allowed=grant[3]
            require(0<len(ids)<=10 and set(ids)<=set(allowed),"请从当前列表选择1至10项")
            require(self.account and self.until>time.monotonic(),"请重新连接邮箱",403)
            return self.account,scope,allowed

    def attachments(self,rt,token,ids):
        bound=(rt.session_id,rt.id,rt.focus_version)
        account,scope,_=self.consume(bound,token,ids,"headers")
        selected={}
        view=[]
        with mailbox.opened(account) as (client,validity):
            require(mailbox.scope_for("local",account,validity)==scope,"邮箱已变更",409)
            for mid in dict.fromkeys(ids):
                require(account is self.account,"授权已失效",403)
                for part in mailbox.parts(client,mid.encode()):
                    key=mid+":"+part["part"]
                    if rt.store.db.execute("SELECT 1 FROM synced WHERE scope=? AND mid=?",(scope,key.encode())).fetchone():
                        continue
                    selected[key]=(mid,part)
                    view.append(dict(id=key,subject=part["subject"],sender=part["mime"],date=str(part["size"])+" B"))
        with self.lock:
            require(account is self.account,"授权已失效",403)
            return dict(token=self.grant(bound,"parts",(scope,selected)),items=view,parts=True)

    def stage(self,rt,token,ids,vision_ids=()):
        from . import vision
        require(set(vision_ids)<=set(ids),"请核对选中附件")
        account=self.account
        with self.lock:
            grant=self.tickets.get(token)
            require(grant and grant[2]=="parts","请先选择邮件及附件",409)
        files=self.accept(rt.id,token,ids,session_id=rt.session_id,focus_version=rt.focus_version)
        files.prepared=[]
        items=[]
        for ident,(name,raw) in zip(dict.fromkeys(ids),files):
            doc=rt.store.prepare_document(name,raw)
            if ident in vision_ids and doc[3].get("method")!="手动核对":
                require(self.account is account and self.until>time.monotonic(),"邮箱已断开",403)
                vision.supplement(doc,(rt.state.get("reported_purchase") or {}).get("reported_paid_cents"))
            files.prepared.append(doc)
            items.append(dict(subject=name,**doc[3]))
        with self.lock:
            require(self.account is account,"授权已失效",403)
            bound=(rt.session_id,rt.id,rt.focus_version,rt.rev)
            return dict(review=True,token=self.grant(bound,"review",files),items=items,
                        target=rt.state.get("case_title") or rt.state.get("label") or "当前对话暂存区")

    def reviewed(self,rt,token,ids):
        with self.lock:
            grant=self.tickets.get(token)
            require(grant,"预览已失效",409)
            if grant[2]=="files":
                return self.accept(rt.id,token,ids)
            bound=(rt.session_id,rt.id,rt.focus_version,rt.rev)
            require(grant[2]=="review" and grant[1]==bound and self.account and
                    min(grant[0],self.until)>time.monotonic(),"请重新预览附件并核对归属",409)
            del self.tickets[token]
            files=grant[3]
            account=self.account
        with mailbox.opened(account) as (_,validity):
            scope=mailbox.scope_for("local",account,validity)
            require(self.account is account and all(k==scope for k,_ in files.mail_keys),"邮箱已变更",409)
        return files

    def accept(self,task,token,ids,*,session_id=None,focus_version=None):
        with self.lock:
            grant=self.tickets.get(token)
            require(grant and grant[0]>time.monotonic(),"预览已过期，请重新查询",409)
            if grant[2]=="files":
                self.tickets.pop(token)
                require(grant[1]==task and 0<len(ids)<=10 and set(ids)<=set(grant[3]),"请选择授权目录文件",409)
                files=AuthorizedFiles(task)
                for i in dict.fromkeys(ids):
                    path,inode,mtime=grant[3][i]
                    stat=path.stat()
                    require((stat.st_ino,stat.st_mtime_ns)==(inode,mtime),"文件已更改，请重新预览")
                    files.append((path.name,read_granted(path)))
                return files
        account,scope,allowed=self.consume((session_id,task,focus_version),token,ids,"parts")
        files=AuthorizedFiles(task)
        with mailbox.opened(account) as (client,validity):
            require(mailbox.scope_for("local",account,validity)==scope,"邮箱已变更",409)
            for i in dict.fromkeys(ids):
                require(account is self.account and self.until>time.monotonic(),"授权已失效",403)
                mid,part=allowed[i]
                raw=mailbox.fetch_part(client,mid.encode(),part)
                require(account is self.account,"授权已失效",403)
                # Never persist a sender-supplied file name.
                kind=next((k for k in ("发票","支付","订单","账单","充值") if k in part["subject"]),"材料")
                files.append((kind+"-"+str(len(files)+1)+part["ext"],raw))
                files.mail_keys.append((scope,i.encode()))
                require(sum(len(x[1]) for x in files)<=40*1024*1024,"附件合计超过40MB")
        return files


def expand(files):
    result=[]
    for name,raw in files:
        if Path(name).suffix.lower()==".eml":
            parts,_=mailbox.unpack(raw)
            require(parts,"邮件中没有支持的附件")
            result.extend((n,b) for n,b,*_ in parts)
        else:
            result.append((name,raw))
    require(len(result)<=20 and sum(len(x[1]) for x in result)<=40*1024*1024,"单次最多 20 份文件、40 MB")
    return result
