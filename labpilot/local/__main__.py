"""Run with python -m labpilot.local. No server, browser or login required."""
import argparse
import json
from .package import export
from getpass import getpass
from .school import default_folder
from .resources import Resources
from .expenses import CATEGORIES
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from fastapi import HTTPException

from ..domain import ROOT, require
from .model import DeepSeek
from .runtime import Runtime, DEMO
from .store import Store, dump
from . import sessions, confirmations
from .tools import default_catalog

HELP = """/new 新对话   /sessions 对话列表   /session 编号 切换对话
/case 在本对话新建事项   /list 事项列表   /use 编号 在本对话切换事项   /show 当前事项
/file 路径 添加一份凭证   /detach 编号 解除关联   /retry 重试未完成输入   /trace 本轮轨迹
/export 导出本事项材料   /category 费用类别   /remember 偏好   /forget 编号
/confirm 确认写入   /cancel 取消   /import 导入已核对的邮件附件
/mail 邮箱地址   /accept 序号1 序号2   /disconnect 断开邮箱   /quit 退出   /help 帮助"""


def product(item):
    return f"{item['title']} · {item['spec']} · ¥{item['reference_cents']/100:.2f} · {item['sku']}"


def render(rt, reply, trace=False):
    print(f"[事项 {rt.id} · {rt.state['agent']}] {reply}")
    for name,data in rt.cards:
        if name=="products":
            print(data.get("source","商品对比"))
            for i,item in enumerate(data["items"],1):
                print(f"  {i}. {product(item)}")
        elif name=="displays":
            for choice in data["items"]:
                print("列表",choice["display"],product(choice["item"]))
        elif name=="selected":
            print("意向商品（不代表已购）", product(data))
        elif name=="policy":
            print("制度适用日",data["as_of"])
            for hit in data["hits"]:
                print(hit["validity"],hit["valid_from"] or "未标明", "至",hit["valid_to"] or "未标明",hit["version"])
                print(f"  {hit['source']} · 第{'、'.join(map(str,hit.get('pages',[hit['page']])))}页\n{hit['text']}")
        elif name=="case_report":
            print("核验快照",data["title"],data.get("verified_at",""),"、".join(data["issues"]) or "当前核验未发现缺件")
        elif name in ("mail","files","history"):
            for i,item in enumerate(data.get("items",[]),1):
                print(i,item.get("subject") or str(item))
        elif name in ("verify","package"):
            print("  核对结果", "；".join(data["issues"]) or "材料核对通过")
            if data["paid_cents"]:
                print(f"  核算金额 ¥{data['paid_cents']/100:.2f}")
    if rt.package_path:
        print("  已导出本地材料包", rt.package_path)
    elif rt.state["docs"] and not rt.report()["issues"]:
        print("  如需打包，请说“帮我导出”或输入 /export")
    if trace:
        print(dump(rt.events))


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description="LabPilot 个人终端")
    p.add_argument("message",nargs="?")
    p.add_argument("--root",type=Path,default=ROOT/"data"/"local")
    p.add_argument("--catalog",type=Path,default=default_catalog())
    p.add_argument("--policies",type=Path,default=default_folder(DEMO))
    p.add_argument("--file",action="append",type=Path,default=[])
    p.add_argument("--allow-dir",type=Path)
    p.add_argument("--trace",action="store_true")
    group=p.add_mutually_exclusive_group()
    group.add_argument("--new",action="store_true")
    group.add_argument("--task",type=int)
    group.add_argument("--session",type=int)
    args=p.parse_args()
    print("DeepSeek · 将发送当前输入、近期对话、商品及制度片段和凭证类型/金额，不发送文件原件。")
    if args.policies==DEMO:
        print("使用虚构演示制度，不代表学校规定。")
    model=DeepSeek()
    resources=Resources(args.allow_dir)
    with closing(Store(args.root)) as store:
        def load(key=None,sid=None):
            return Runtime(store,key,model,args.catalog,args.policies,resources,session_id=sid)
        rt=load(0 if args.new else args.task,args.session)
        single=bool(args.message or args.file)
        if not single:
            print(HELP)
        while True:
            try:
                files=args.file if single else []
                text=(args.message or "核对凭证") if single else input(f"对话 {rt.session_id} · 事项 {rt.id} › ").strip()
                if text in ("/quit","/exit"):
                    break
                if text=="/new" or text.startswith("/session "):
                    rt=load(0) if text=="/new" else load(sid=int(text.split()[1]))
                    print("当前对话",rt.session_id,"事项",rt.id)
                elif text=="/sessions":
                    for item in sessions.sidebar(store.db):
                        print(item["id"],item["title"],"当前事项",item["active_case_id"])
                elif text=="/case" or text.startswith("/use "):
                    rt.focus(0 if text=="/case" else int(text.split()[1]))
                    rt=load(sid=rt.session_id)
                    print("当前事项",rt.id)
                elif text.startswith("/mail "):
                    resources.connect(text[6:].strip(),getpass("IMAP 授权码 › "))
                    print("已连接，输入「查邮箱」预览")
                elif text=="/disconnect":
                    resources.disconnect()
                elif text in ("/confirm","/cancel"):
                    card=confirmations.pending(rt)
                    require(card,"没有待处理的确认单")
                    print(confirmations.decide(rt,card["id"],card["id"]+text,text=="/confirm"))
                    rt=load(sid=rt.session_id)
                elif text=="/import":
                    view=next((d for k,d in reversed(rt.cards) if k=="review"),None)
                    require(view,"请先核对附件")
                    raw=resources.reviewed(rt,view["token"],[])
                    render(rt,rt.turn("核对所选凭证",rawfiles=raw),args.trace)
                elif text.startswith("/accept "):
                    view=next((d for k,d in reversed(rt.cards) if k in ("mail","files") and d.get("token")),None)
                    require(view,"请先预览")
                    indices=[int(i) for i in text.split()[1:]]
                    require(all(i>0 for i in indices),"序号从 1 开始")
                    ids=[view["items"][i-1]["id"] for i in indices]
                    if view.get("start"):
                        parts=resources.attachments(rt,view["token"],ids)
                        rt.cards.append(("mail",parts))
                        print("用 /accept 选择附件，若没有可用附件请手动上传")
                        for i,item in enumerate(parts["items"],1):
                            print(i,dump(item))
                    elif view.get("parts"):
                        stage=resources.stage(rt,view["token"],ids)
                        rt.cards.append(("review",stage))
                        print(dump(stage["items"]),"核对后用 /import 导入",stage["target"])
                    else:
                        raw=resources.accept(rt.id,view["token"],ids)
                        render(rt,rt.turn("核对凭证",rawfiles=raw),args.trace)
                elif text.startswith("/category "):
                    require(text[10:] in CATEGORIES,str(CATEGORIES))
                    render(rt,rt.turn("核对凭证",expense_type=text[10:]))
                elif text.startswith("/remember "):
                    store.preference(text[10:])
                    print(store.preferences())
                elif text.startswith("/forget "):
                    with store.db:
                        store.db.execute("DELETE FROM prefs WHERE id=?",(int(text.split()[1]),))
                elif text=="/list":
                    for row in store.db.execute("SELECT id,title,status FROM cases ORDER BY id DESC"):
                        print(*row)
                elif text=="/show":
                    print(dump(rt.inspect()),rt.state["status"])
                elif text.startswith("/detach "):
                    rt.detach(int(text.split()[1]))
                    print("已解除关联，原件和本地副本均保留。")
                elif text=="/export":
                    print(export(rt))
                elif text=="/trace":
                    print(dump(rt.events))
                elif text=="/help":
                    print(HELP)
                elif text:
                    if text=="/retry":
                        text=rt.state["pending"]
                        require(text,"没有待重试的输入")
                    elif text.startswith("/file "):
                        files=[Path(text[6:].strip().strip('"').strip("'"))]
                        text="核对凭证"
                    render(rt,rt.turn(text,files),args.trace)
                if card:=confirmations.pending(rt):
                    print("待确认",dump(card)," /confirm 确认写入，/cancel 取消")
            except (EOFError,KeyboardInterrupt):
                break
            except (HTTPException,OSError,ValueError,sqlite3.Error,IndexError) as e:
                print("未完成",getattr(e,"detail",str(e)))
                if single:
                    return 1
                rt=load(sid=rt.session_id)
            if single:
                break
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except HTTPException as exc:
        raise SystemExit(exc.detail)
