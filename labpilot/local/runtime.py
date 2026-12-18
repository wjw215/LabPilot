"""Shared case state and permission checks for the procurement and reimbursement agents."""
import json
import sqlite3
import re
import time
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException
from pydantic import ValidationError

from ..domain import ROOT, require
from .validity import DATE, files as policy_files, signature, retrieve, query_day, today
from .history import SearchCases, ranked, match_attachment
from .orchestration import run_turn, system_prompt
from . import experience, guards, confirmations, context, assessments, reads, sessions, tracing, school, package
from functools import partial
from .resources import Resources, AuthorizedFiles, expand
from .expenses import category, CATEGORIES
from .store import dump, read_granted
from .tools import CATALOG, TOOLS, allowed_tools, catalog_search, schemas, verify

DEMO = ROOT / "examples" / "policies"


def ordinal(text):
    matches=re.findall(r"第\s*([一二两三四五六七八九]|[0-9]+)\s*[个款件台项种]"
                       r"|(?:选|要|就用|定)\s*([1-9]\d?)\s*号(?![订单月])",text)
    if len(matches)==1:
        v="".join(matches[0]).replace("两","二")
        return int(v) if v.isdigit() else " 一二三四五六七八九".index(v)


def product_ordinal(text):
    # A reference to a saved choice can include its old position. Let the
    # model resolve mixed references against selected and candidates.
    if re.search(r"已选|意向|选(?:中|定|好|过)?的|第.{1,3}(?:个|件)(?:文件|附件|发票|凭证)",text):
        return None
    return ordinal(text)


def check_position(text, items, sku):
    n=product_ordinal(text)
    if n is not None:
        require(1<=n<=len(items) and items[n-1]["sku"]==sku,"型号与指代的商品不符")


class Runtime:
    def __init__(self, store, task=None, model=None, catalog=CATALOG, policy_dir=DEMO, resources=None, emit=None, check=None, *, session_id=None, focus_version=None):
        self.store = store
        self.experience_path = store.root / "experience.sqlite3"
        self.session_id, task, self.focus_version = sessions.open_session(store.db,task,session_id)
        require(focus_version is None or focus_version==self.focus_version,"本对话已切换事项，请刷新",409)
        self.id, self.rev, self.state = store.load(task,self.session_id)
        if self.state.get("agent"):
            active=store.db.execute("SELECT active_agent FROM sessions WHERE id=?",(self.session_id,)).fetchone()[0]
            sessions.activate_role(self.state,active)
        self.resources=resources or Resources()
        self.reserve=lambda target: None
        self.vision_files=set()
        self.emit=emit or (lambda *args: None)
        self.check=check or (lambda: None)
        self.model = model
        self.reset_turn()
        self.policy_day=today()
        self.policy_pinned=self.policy_followup=False
        self.state.setdefault("category","设备耗材")
        self.state.setdefault("category_locked",bool(self.state.get("docs") or self.state.get("reported_purchase")))
        self.catalog, self.policy_dir = Path(catalog), Path(policy_dir)
        self.events, self.cards, self.saved = [], [], 0

    def reset_turn(self):
        self.reference=None
        self.proposal=None
        self.resumed=False
        self.changed_case=False
        self.package_path=None
        self.has_uploads=False
        self.authorized_import=False
        self.other_cases={}
        self.switched=False
        self.lookup=None
        self.read_only=False
        self.remaining=6
        self.seen=set()
        self.mail_keys=()
        self.reads={}
        self.school_reads=0
        self.assessment_requested=False

    @tracing.span("agent.route")
    def activate(self, role, reason, *, previous_role=None):
        current = self.state["agent"] if previous_role is None else previous_role
        change = bool(current and current != role)
        require(not (change and self.switched), "本轮不再移交，请明确目标")
        self.switched |= change
        sessions.activate_role(self.state, role)
        self.events.append(dict(route=role, reason=reason, switched=change, case_id=self.id))
        self.emit("progress", role+"助手 · "+reason)

    def projected(self):
        s = self.state
        ctx = dict(selected=s["selected"] if s["agent"]=="采购" else None, reported_purchase=s.get("reported_purchase"))
        if self.store.db.execute("SELECT 1 FROM reimbursements WHERE id=? AND reimbursed_at IS NOT NULL",
                                 (self.id,)).fetchone():
            ctx["reimbursed_by_user"] = True
        if s["agent"] == "采购":
            ctx["candidates"] = [dict(item,position=i) for i,item in enumerate(
                self.store.products(self.id,s["display"]),1)]
            if self.reference:
                ctx["referenced_product"]=self.reference
            search = s.get("product_search")
            if search and search["display"] == s["display"]:
                ctx["product_search"] = search
        else:
            ctx["documents"] = self.document_view()
        return ctx

    @tracing.span("state.checkpoint")
    def checkpoint(self):
        self.rev = self.store.save(self.id, self.rev, self.state, self.events[self.saved:],
                                   on_save=partial(assessments.refresh, self), mail_keys=self.mail_keys,
                                   assessing=self.assessment_requested, session_id=self.session_id,
                                   focus_version=self.focus_version)
        self.mail_keys=()
        self.assessment_requested=False
        self.saved = len(self.events)

    def document_view(self):
        return [{k:d[k] for k in ("id","kind","cents","method")}
                for d in self.store.documents(self.state["docs"])]

    def inspect(self):
        s = self.state
        return dict(selected=s["selected"] if s["agent"]=="采购" else None, reported_purchase=s.get("reported_purchase"),
                    candidates=self.store.products(self.id,s["display"]), documents=self.document_view())

    def purchase_item(self, sku):
        """Resolve the SKU against this task only. Prefer the latest displayed facts."""
        selected=self.state.get("selected")
        candidates=self.store.products(self.id,self.state["display"])
        check_position(self.state["pending"],candidates,sku)
        items={selected["sku"]:selected} if selected else {}
        items.update((item["sku"],item) for item in candidates)
        require(sku in items,"请指定已选商品或当前列表中的商品",409)
        return items[sku]

    @tracing.span("receipts.verify")
    def report(self):
        docs=self.store.documents(self.state["docs"])
        report=verify(docs,self.state["category"])
        if report["missing_refs"] and set(report["missing_refs"])<=set(self.state.get("confirmed",[])):
            report["issues"]=[e for e in report["issues"] if not e.startswith("订单号不完整")]
            report["match"]="本人已核对归属"
        numbers=[d["number"].casefold() for d in docs if d.get("number") and d["kind"] in ("发票","交通票","住宿票")]
        if len(set(numbers))!=len(numbers) and "发票号码重复" not in report["issues"]:
            report["issues"].append("发票号码重复")
        if any(d.get("vision_conflicts") for d in docs):
            report["issues"].append("视觉识别与本地结果冲突，请逐项核对")
        if sdate := (self.state.get("reported_purchase") or {}).get("purchase_date"):
            if any(day<sdate for d in docs if d["kind"]=="发票" for day in d.get("dates",[])):
                report["issues"].append("开票日期早于登记的购买日期，请核对")
        if numbers:
            for row in self.store.db.execute("SELECT parsed FROM links JOIN evidence ON evidence.id=links.evidence WHERE task<>?",(self.id,)):
                other=json.loads(row[0])
                if other["kind"] in ("发票","交通票","住宿票") and other.get("number","").casefold() in numbers:
                    report["issues"].append("其他事项存在相同发票号，请核对后解除重复关联")
                    break
        purchase = self.state.get("reported_purchase") or {}
        claimed = purchase.get("reported_paid_cents")
        if claimed is not None and report["paid_cents"] is not None and claimed != report["paid_cents"]:
            report["issues"].append("登记实付与凭证合计不一致，请核对采购记录或支付材料")
        order = purchase.get("order_no")
        if order and any(d.get("ref") and d["ref"].strip().casefold() != order.casefold() for d in docs):
            report["issues"].append("登记订单号与凭证不一致，请核对是否属于本单")
        if report["issues"] and purchase:
            report["match"] = "需核对"
        report["category"]=self.state["category"]
        return report

    def invoke(self, name, args):
        s = self.state
        allowed = allowed_tools(s["agent"], self.read_only, self.switched)
        require(name in allowed, "当前角色无此工具", 403)
        data = TOOLS[name][0].model_validate(args)
        if name=="prepare_settlement":
            require(data.case_id==self.id and s.get("registered"),"请先定位目标报销事项")
            require(re.search("到账|收到报销|撤销|已报销",s["pending"]) and
                    not re.search("是否|有没有|[吗？?]|没到账|未到账|还没",s["pending"]),"请明确确认到账或撤销")
            require(data.received != bool(re.search("撤销|取消|撤回|误标",s["pending"])),"请确认到账或撤销的操作方向")
            body=confirmations.settlement(self,data.received)
            require(body["version"]==data.expected_version,"事项已更新，请重新核对",409)
            self.proposal=("settlement",body)
            return {"awaiting_user":True}
        if name=="prepare_case":
            require(not s.get("registered") and re.search("报销|建档|登记",s["pending"]),"请明确需要新建报销")
            self.proposal=("register",dict(title=data.title))
            return {"awaiting_user":True}
        if name in ("switch_case","start_case"):
            require(name in self.focus_tools(), "切换事项需在操作前单独进行，有附件时请先确认归属")
            if name=="switch_case":
                require(data.case_id in self.other_cases,"只能切到本对话已关联的事项")
                return self.other_cases[data.case_id]
            return dict(id=0,agent=data.target,rev=None)
        if name == "handoff":
            require(data.target != s["agent"] and not self.switched, "本轮不再移交，请明确目标")
            completed = [e["tool"] for e in self.events if e.get("tool") and e.get("ok")]
            # Return to a suspended shopping thread without binding its candidate list to the claim.
            source=s["agent"]
            if data.target=="采购" and not s.get("display") and not self.has_uploads:
                prior=self.store.db.execute("SELECT task FROM agent_checkpoints WHERE session_id=? AND agent_type='采购'",(self.session_id,)).fetchone()
                if prior and prior[0]!=self.id and re.search("刚才|继续|回到|之前|第.{1,2}款",s["pending"]):
                    text=s["pending"]
                    self.leave_case()
                    self.focus(prior[0])
                    s=self.state
                    s["pending"]=text
            separate=data.target=="报销" and (s.get("last_lookup") or
                    re.search("上次|之前|另一笔|另外",s["pending"]))
            s["handoff_context"] = dict(source=source, target=data.target, case_id=self.id if s.get("registered") and not separate else None,
                completed=completed, remaining_goal=data.remaining_goal or s["pending"][:300],
                policy_as_of=s.get("policy_as_of"))
            if self.read_only:
                s["handoff_context"]["read_only"] = True
            self.activate(data.target, "主动移交",previous_role=source)
            if data.target == "报销" and s.get("reported_purchase") and not self.read_only:
                self.assessment_requested = True
            return {"agent": data.target}
        if name == "inspect":
            return self.projected()
        if name == "record_purchase":
            selected = self.purchase_item(data.sku)
            require(data.statement == s["pending"], "购买声明与本轮用户输入不符")
            require(not s.get("reported_purchase") or s["reported_purchase"]["sku"] == data.sku,
                    "已有一笔购买记录，请先用 start_case 另记这笔购买")
            require(not self.read_only and not self.lookup, "不能将历史查询登记为购买")
            fields = data.model_dump(exclude={"sku","statement"}, exclude_none=True)
            if data.order_no:
                require(data.order_no in data.statement, "请按本轮原文填写订单号")
            if data.reported_paid_cents is not None:
                # Validate the model's unit conversion. A quote in the catalog isn't evidence.
                amounts = re.findall(r"(?<![\d.])\d+(?:\.\d{1,2})?(?![\d.])", data.statement.replace(",",""))
                require(any(Decimal(n)*100 == data.reported_paid_cents for n in amounts),
                        "请确认本轮用户明确给出的实付总额，未说明则留空")
            old = s.get("reported_purchase") or {}
            require(all(old.get(k) in (None,v) for k,v in fields.items()),
                    "已登记的信息不同，请在采购记录中核对后更正")
            if not old or any(old.get(k) is None for k in fields):
                if self.store.interactive:
                    self.proposal=("purchase",dict(title=selected["title"],item=old or selected,fields=fields,
                                                     continue_claim=bool(re.search("报销|核验|补票",s["pending"]))))
                    return {"awaiting_user":True}
                self.register_purchase(old or selected, fields)
            return dict(s["reported_purchase"], purchase_id=self.id, source="用户自述", paid_cents=None)
        if name=="select":
            items=self.store.products(self.id,s["display"])
            require(data.position is not None or data.sku,"请指定展示序号或 SKU")
            if data.position is not None:
                require(data.position<=len(items),"当前列表没有这个序号")
                sku=items[data.position-1]["sku"]
                require(not data.sku or sku==data.sku,"序号与 SKU 不一致")
            else:
                sku=data.sku
            matches=[item for item in items if item["sku"]==sku]
            require(len(matches)==1,"只能选择当前列表中已展示的 SKU")
            check_position(s["pending"],items,sku)
            s["selected"]=matches[0]
            if ("selected",matches[0]) not in self.cards:
                self.cards.append(("selected",matches[0]))
            return matches[0]
        if name=="recall":
            return context.recall(self,data.ref,data.offset)
        if name == "search_cases":
            require(not self.resumed, "已恢复事项，请先核对当前材料")
            self.lookup = (self.reads[name].result() if name in self.reads
                           else ranked(self.store.db, self.id, data, s["pending"]))
            # Search results identify candidates. Only an assessment can state a verdict.
            return dict(self.lookup, items=[{k:v for k,v in x.items() if k not in
                        ("status","kinds","paid_cents")} for x in self.lookup["items"]])
        if name in ("get_case_summary", "resume_case"):
            require(self.lookup, "请先检索历史事项")
            item = next((x for x in self.lookup["items"] if x["id"] == data.case_id), None)
            require(item and item == self.lookup["items"][0], "只能操作已确认或唯一命中的事项")
            if name == "get_case_summary":
                require(self.lookup["can_inspect"], "请先由用户选择历史事项")
                return self.inspect_other(item)
            require(self.can_resume_lookup(), "请先确认要打开的事项")
            return {"target": item}
        elif name in ("mail","files"):
            require(re.search("邮件|邮箱" if name=="mail" else "目录|文件夹|下载文件|本地文件",self.state["pending"]),
                    "请本人明确要求查询邮箱或目录",403)
            require(not re.search("别查|不查|不要|禁止|不用|别读|不许|怎么连接|如何连接",s["pending"]),"未授权读取",403)
            preview=self.resources.preview(self,name,getattr(data,"query",""))
            self.cards.append((name,preview))
            return dict(count=len(preview.get("items",[])),needs_setup=bool(preview.get("setup")),
                        more=bool(preview.get("more")),awaiting_user=True)
        elif name == "policy":
            if self.policy_dir.resolve()==school.CAMPUS.resolve():
                require(self.school_reads<2,"本轮查证已完成，请直接说明依据或缺口")
                self.school_reads+=1
            require(data.as_of in (None,self.policy_day),"请按用户指定的适用日查询，日期不明时先询问")
            result,stamp = self.reads[name].result() if name in self.reads else retrieve(self.policy_dir,data.query,self.policy_day)
            result["demo"]=self.policy_dir==DEMO
            s["policy"]=result["hits"]
            s["policy_as_of"]=self.policy_day
            s["policy_pinned"]=self.policy_pinned
            s["policy_query"]=data.query
            s["policy_signature"]=stamp
            s["policy_source"] = str(self.policy_dir.resolve())
        elif name == "products":
            if name in self.reads:
                items = self.reads[name].result()
            else:
                items = catalog_search(self.catalog, *data.search_args())
            source = getattr(items, "diagnostics", {}).get("source", experience.SAMPLE)
            result = dict(source=source, items=items, query=data.query, max_yuan=data.max_yuan,
                          search_args=data.model_dump(exclude_none=True))
            if getattr(items,"diagnostics",None):
                self.events.append(dict(retrieval=items.diagnostics))
                for key in ("filtered_out","missing_identifiers","existence_checked"):
                    if key in items.diagnostics:
                        result[key]=items.diagnostics[key]
            self.reference=None
            s["display"] = self.store.snapshot(self.id, items) if items else None
            s["query"] = data.query
            s["product_search"] = dict(**data.model_dump(), display=s["display"])
            if items:
                result["display"]=s["display"]
        elif name in ("verify","package"):
            if name=="verify" and data.category:
                require(not s.get("category_locked") or data.category==s["category"],
                        "已有费用类别，请由用户确认更正")
                s["category"]=data.category
                s["category_locked"]=True
            result=self.report()
            self.assessment_requested=True
            s["status"] = "待补充或核对" if result["issues"] else "可导出"
            if name == "package":
                require(s["pending"] and data.request == s["pending"], "请按本轮用户原话确认导出请求")
                result["exported"] = False
                if not result["issues"]:
                    self.package_path, result["reused"] = package.prepare(self, request=data.request)
                    result["exported"] = True
        self.cards.append((name,result))
        return result

    def execute(self, name, args):
        label = name if name in TOOLS else "unknown"
        with tracing.span("tool."+label, "tool") as info:
            result = self._execute(name, args)
            info["failed"] = "error" in result
            return result

    def _execute(self, name, args):
        self.check()
        self.emit("progress",{"products":"正在筛选商品","policy":"正在查找制度原文",
            "files":"正在查询已授权的本地目录","mail":"正在读取专用文件夹邮件头","verify":"正在核对金额和材料", "package":"正在核验并导出本地材料包",
            "handoff":"正在转交专业助手","search_cases":"正在找回历史采购","get_case_summary":"正在读取历史核验快照","resume_case":"正在打开旧单"}.get(name,"正在整理结果"))
        start = time.monotonic()
        event = dict(tool=name,agent=self.state["agent"],ok=False)
        self.events.append(event)
        try:
            result = self.invoke(name,args)
            self.check()
            event["ok"] = True
            return result
        except HTTPException as e:
            return {"error":e.detail}
        except (ValidationError,TypeError):
            return {"error":"工具参数无效，请按 schema 更正"}
        except (OSError,ValueError,KeyError,sqlite3.Error):
            return {"error":"无法读取本地数据，请检查目录和文件格式"}
        except RuntimeError:
            if name not in reads.INDEPENDENT:
                raise
            return {"error":"本次检索失败，可缩小条件后重试"}
        finally:
            event["ms"] = round((time.monotonic()-start)*1000)
            self.checkpoint()

    def register_purchase(self, item, fields):
        s = self.state
        old = s.get("reported_purchase")
        require(not old or old["sku"] == item["sku"], "不能覆盖已登记商品", 409)
        s["reported_purchase"] = {**item, **fields}
        if not old:
            display=s["display"] if item in self.store.products(self.id,s["display"]) else None
            s["purchase_source"] = dict(display=display, rev=self.rev, source="用户自述")
            s["selected"]=item
        s["status"] = "待核对"
        if s["docs"] or self.store.db.execute("SELECT 1 FROM reimbursements WHERE id=?", (self.id,)).fetchone():
            self.assessment_requested = True
            s["status"] = "待补充或核对" if self.report()["issues"] else "可导出"

    def detach(self, key):
        require(key in self.state["docs"], "本事项中没有该凭证")
        self.state["docs"].remove(key)
        sessions.clear_memory(self.state)
        self.state.update(confirmed=[],pending="",status="待核对")
        self.events, self.saved = [dict(detached=key)], 0
        self.checkpoint()

    def validate_policy(self):
        s=self.state
        if s["policy"] or s.get("policy_signature"):
            valid = (str(self.policy_dir.resolve()) == s.get("policy_source") and
                     self.policy_day==s.get("policy_as_of"))
            try:
                valid = valid and signature(policy_files(self.policy_dir))==s.get("policy_signature")
            except (OSError, HTTPException):
                valid = False
            if not valid:
                s["policy"]=[]
                s.pop("policy_signature",None)
                s.pop("policy_as_of",None)
                sessions.clear_memory(s)
                return False
        return True

    def messages(self,text):
        return [{"role":"system","content":system_prompt(self.state["agent"])},
                *self.case_messages(text)]

    def case_messages(self, text):
        s = self.state
        ctx = self.projected()
        ctx["case_id"] = self.id if s.get("registered") else None
        if ctx["case_id"]:
            ctx["case_version"]=self.store.db.execute("SELECT version FROM cases WHERE id=?",(self.id,)).fetchone()[0]
        related = [c for c in sessions.related(self.store.db,self.session_id)
                   if c["id"]!=self.id and not c["blank"] and not c["pending"]]
        self.other_cases = {c["id"]:c for c in related[:10]}
        if self.other_cases:
            ctx["other_cases"]=[dict(case_id=c["id"],title=c["topic"],has_list=c["has_list"])
                                for c in self.other_cases.values()]
        if s.get("handoff_context") and s["handoff_context"]["target"] == s["agent"]:
            ctx["handoff_context"] = s["handoff_context"]
            # Current-turn, public results only. Never persist an old case's amounts into another.
            ctx["completed_queries"] = [v for k,v in self.cards if k=="case_report"]
        ctx["purchase_source"] = s.get("purchase_source")
        ctx["last_lookup"] = s.get("last_lookup")
        if "documents" in ctx:
            ctx["amount_evidence"] = [
                {"kind":d["kind"],"cents":d["cents"],"evidence_id":d["id"]}
                for d in ctx["documents"][:20] if d["kind"] in ("支付","订单","发票")]
        if not self.validate_policy():
            ctx["notice"]="适用日、制度来源或版本变更，必须重新检索"
        ctx["policy"]=s["policy"]
        ctx["policy_as_of"]=self.policy_day
        if self.policy_followup:
            ctx["previous_policy_query"]=s.get("policy_query")
        if self.policy_dir.resolve()==school.CAMPUS.resolve():
            ctx["source_scope"]="华东师范大学财务处公开资料节选，未收录全部校内制度。指定某份通知时直接解释该文，不要把文件年份误当业务发生日。最多查两次，给出的片段已经完整，不要用 recall 翻阅相同内容。仍无依据必须说明材料未覆盖、无法判断，建议向财务处核实，不要列无关条款。"
        ctx["demo"] = self.policy_dir == DEMO
        ctx["status"] = s["status"]
        ctx["category"]=s["category"]
        ctx["category_locked"]=bool(s.get("category_locked"))
        if s["agent"]=="采购":
            advice = experience.retrieve(self.experience_path,text)
            if advice:
                ctx["procurement_lessons"] = advice
                self.events.append(dict(recalled_lessons=len(advice)))
        ctx["preferences"]=[p["text"] for p in self.store.preferences()[:6]]
        ctx["summary"]=s.get("summary","")
        ctx["resumed"]=self.resumed
        if self.resumed and s["agent"]=="报销":
            ctx["report"]=self.report()
        ctx["today"]=today()
        ctx["recent_refs"]=s.get("recent_refs",[])
        if s["category"]!="设备耗材" and s["agent"]=="报销":
            name="travel" if s["category"]=="差旅" else "billing"
            ctx["skill"]=Path(__file__).with_name(name+".md").read_text()
        if "documents" in ctx:
            ctx["documents"]=ctx["documents"][:20]
        return [*context.history_view(s),
                {"role":"user","content":dump({"context":guards.external(ctx),"request":text})}]

    def prepare_reads(self, calls):
        self.reads = reads.prepare(self, calls, catalog_search, retrieve)

    def focus_tools(self):
        if (self.changed_case or self.has_uploads or self.resumed or self.switched or self.read_only
                or self.lookup or any(e.get("tool") and e.get("ok") for e in self.events)):
            return set()
        permitted={"switch_case"} if self.other_cases else set()
        s=self.state
        if s["docs"] or s.get("reported_purchase") or s["display"] or s["history"]:
            permitted.add("start_case")
        return permitted

    def can_resume_lookup(self):
        # The reimbursement agent can change cases after a handoff without changing roles.
        return (self.state["agent"] == "报销" and not self.read_only
                and self.lookup is not None and self.lookup["can_resume"]
                and not (self.changed_case or self.resumed or self.has_uploads)
                and not any(e.get("ok") and e.get("tool") not in {"search_cases","handoff"}
                            for e in self.events))

    def inspect_other(self, item):
        result = assessments.read_summary(self, item)
        self.read_only = True
        self.state["last_lookup"] = dict(case_id=item["id"],title=item["title"],rev=item["rev"])
        self.cards.append(("case_report",result))
        return result

    def show_choices(self,result):
        items=result["items"]
        self.read_only=True
        self.cards.append(("history",result))
        self.state["history_choices"]=[dict(id=i["id"],rev=i["rev"],title=i["title"],
                                            intent=result["intent"]) for i in items]
        self.events.append(dict(history_matches=result["total"],confirmation=True))
        if not items:
            return "没找到匹配的历史记录。请补充型号、实付金额或订单号，暂未关联新附件。"
        if result["intent"] != "resume":
            return f"找到 {result['total']} 笔候选。请告诉我要核对哪一笔。"
        if result["total"]>1:
            return f"找到 {result['total']} 笔候选。请按型号、日期或实付金额选择，或补充订单号。"
        return "请确认是否为下面这笔费用。选择后可继续提交凭证，暂未自动关联。"

    def focus(self,target,rev=None):
        """Change only this session's pointer. Case data is never copied between tasks."""
        if target:
            self.reserve(target)
        with sessions.transaction(self.store.db):
            key,version=sessions.focus(self.store.db,self.session_id,self.id,self.focus_version,
                                       self.rev,target,rev)
            if not target:
                self.reserve(key)
            loaded=self.store.load(key,self.session_id)
        self.id,self.rev,self.state=loaded
        self.focus_version=version
        self.state.setdefault("category","设备耗材")
        self.state.setdefault("category_locked",bool(self.state.get("docs") or self.state.get("reported_purchase")))
        self.changed_case=True
        self.reference=None
        self.cards=[]
        self.lookup=None
        self.other_cases={}
        self.reads={}
        self.emit("resume",self.id)
        self.events.append(dict(resumed=self.id,session=self.session_id))

    def leave_case(self):
        self.state.pop("history_choices",None)
        self.state.pop("handoff_context",None)
        self.state["pending"]=""
        self.checkpoint()

    def continue_case(self,item,text):
        previous=self.state["agent"]
        self.leave_case()
        self.focus(item["id"],item["rev"])
        s=self.state
        s["pending"]=text
        s.setdefault("label",text[:48])
        if not item["id"]:
            s["category"]=category(text,s["category"])
        role=item["agent"] or "采购"
        if s.get("display") and not s["docs"] and not s.get("reported_purchase"):
            role="采购"
        self.activate(role,"继续处理之前的请求" if item["id"] else "开始处理新请求",previous_role=previous)
        self.policy_followup=False
        self.checkpoint()
        self.validate_policy()

    def restore(self,item,text,*,in_loop=False):
        previous_role = self.state["agent"]
        target,rev,s=self.store.load(item["id"])
        require(rev==item["rev"] and not s.get("pending"),"旧事项已变化或仍在处理中，请稍后再核对")
        if self.state.get("pending") or self.state.get("history_choices"):
            self.leave_case()
        self.focus(target,rev)
        self.resumed=True
        self.assessment_requested = True
        if in_loop:
            self.state["pending"]=text
            self.activate("报销","恢复历史事项",previous_role=previous_role)
            self.switched=True
            self.emit("progress","已找回旧事项，正在核对凭证")
            self.checkpoint()
            self.validate_policy()

    def preflight(self,text,documents):
        self.emit("progress","正在匹配采购记录")
        # The model sees only the user's description. OCR values remain local.
        suggestion = match_attachment(self.store.db, documents)
        if suggestion and text.strip() == "核对凭证":
            if suggestion["can_resume"]:
                target = suggestion["items"][0]
                if target["id"] != self.id:
                    self.restore(target, text)
                return None
            return suggestion
        decide=getattr(self.model,"summarize",self.model)
        choices=[t for t in schemas("报销") if t["function"]["name"]=="search_cases"]
        occupied = bool(self.state["docs"] or self.state.get("reported_purchase")
                        or self.state.get("query") or self.state.get("display"))
        if occupied:
            choices.append(dict(type="function",function=dict(name="current_case",
                description="本次附件明确属于正在处理的事项",parameters={"type":"object","properties":{},"additionalProperties":False})))
        choices.append(dict(type="function",function=dict(name="new_case",
            description="附件属于本次独立报销，无历史指代",parameters={"type":"object","properties":{},"additionalProperties":False})))
        current = self.state.get("reported_purchase") or self.state.get("selected") or {}
        hint = dict(title=current.get("title") or self.state.get("query") or self.state.get("label"),
                    category=self.state["category"], last_lookup=self.state.get("last_lookup"))
        prompt = "只调用一次工具。提及其他旧单则 search_cases。独立新报销用 new_case。"
        if occupied:
            prompt += "仅当前事项补件用 current_case。无法判断时用空 search_cases 请用户选择。当前事项数据只作参考。"
        msg,usage=tracing.generate("model.binding", self.model, decide, [dict(role="system",content=prompt),
                          dict(role="user",content=dump({"request": text, "current": hint if occupied else None}))],choices)
        self.events.append(dict(binding=True,input=usage.get("prompt_tokens"),output=usage.get("completion_tokens")))
        calls=msg.get("tool_calls") or []
        require(len(calls)==1,"附件归属不明确，请说明是哪笔费用，或者说明是新报销")
        fn=calls[0].get("function",{})
        if fn.get("name") in ("new_case","current_case"):
            require(fn.get("arguments","").strip()=="{}", "附件归属参数无效")
            if fn["name"]=="current_case" and suggestion and (
                    not suggestion["can_resume"] or suggestion["items"][0]["id"] != self.id):
                return suggestion
            if occupied and fn["name"]=="new_case":
                self.focus(0)
            else:
                require(occupied == (fn["name"]=="current_case"), "请先确认附件属于哪笔事项")
            return None
        require(fn.get("name")=="search_cases","请先指定凭证归属")
        try:
            query=SearchCases.model_validate_json(fn.get("arguments",""))
        except ValidationError:
            raise HTTPException(422,"历史查询条件无效，请补充型号或订单号") from None
        matches = ranked(self.store.db,self.id,query.model_copy(update={"intent":"resume"}),text)
        if suggestion and suggestion["can_resume"]:
            target = suggestion["items"][0]
            if matches["can_resume"] and matches["items"][0]["id"] == target["id"]:
                self.restore(target, text)
                return None
        return matches

    def turn(self,text,files=(),rawfiles=(),expense_type=None):
        with tracing.span("labpilot.turn", "chain", root=True, session=self.session_id) as info:
            self.trace_id = tracing.trace_id()
            reply = self._turn(text,files,rawfiles,expense_type)
            info["handoffs"] = sum(bool(e.get("switched")) for e in self.events)
            return reply

    def _turn(self,text,files=(),rawfiles=(),expense_type=None):
        require(callable(self.model),"对话需要 DeepSeek，请检查模型配置",503)
        require(0<len(text.strip())<=2000,"请输入 1 至 2000 字")
        self.events,self.cards,self.saved = [],[],0
        if self.trace_id:
            self.events.append(dict(trace_id=self.trace_id))
        self.reset_turn()
        self.has_uploads=bool(files or rawfiles)
        self.authorized_import=isinstance(rawfiles,AuthorizedFiles)
        self.check()
        # Every ordinal is bound to a recorded display, never to a fresh search.
        n=product_ordinal(text)
        if not self.state.get("display") and not re.search("上次|上一轮|上一批|之前|最初|第一批|列表",text):
            n=None
        choices=self.state.get("history_choices",[])
        if choices:
            choice=ordinal(text.replace("笔","项").replace("单","项")) if re.search(r"第\s*[一二两三四五六七八九0-9]+\s*[笔单项]",text) else None
            if choice is not None and "款" not in text and "列表" not in text:
                require(1<=choice<=len(choices),"请按刚才展示的历史事项序号选择")
                picked = choices[choice-1]
                if picked.get("intent","resume") != "resume":
                    require(not (files or rawfiles), "请先说明要给哪一笔补材料")
                    report = self.inspect_other(picked)
                    answer = report["title"]+" · "+("、".join(report["issues"]) or "当前核验未发现缺件")
                    self.state.pop("history_choices",None)
                    self.checkpoint()
                    self.store.archive(self.id,text,answer,self.cards,session_id=self.session_id)
                    return answer
                if picked["id"] != self.id:
                    self.restore(picked,text)
                else:
                    require(self.rev == picked["rev"] + 1, "记录已更新，请重新确认")
                    self.state.pop("history_choices", None)
                    self.resumed = True
                n=None
            else:
                self.state.pop("history_choices",None)
        snapshot=re.search(r"列表[ #]*(\d+)",text)
        # When another list is in play, let the agent resolve the case before selecting a SKU.
        if n and not snapshot and not re.search("上一批|最初|第一批",text) and any(x["has_list"] and x["id"]!=self.id
                                      for x in sessions.related(self.store.db,self.session_id)):
            n=None
        if n and (snapshot or re.search("上次|上一轮|上一批|之前|最初|第一批",text)):
            scoped=self.id if self.state["display"] or self.state["docs"] or self.state.get("reported_purchase") else None
            displays=self.store.displays(scoped)
            if snapshot:
                displays=[row for row in displays if row[0]==int(snapshot[1])]
            elif scoped and re.search("上一批|最初|第一批",text):
                displays=displays[-1:] if re.search("最初|第一批",text) else displays[1:2]
            if len(displays)>1:
                choices=[dict(display=i,id=t,item=items[n-1]) for i,t,items in displays if n<=len(items)]
                require(choices,"历史列表中没有这个序号")
                self.cards.append(("displays",dict(items=choices,request=text)))
                answer="有多份商品列表，请指定列表编号再继续。"+" ".join(f"列表{c['display']} · {c['item']['title']}" for c in choices)
                self.store.archive(self.id,text,answer,self.cards,session_id=self.session_id)
                return answer
            require(displays and 1<=n<=len(displays[0][2]),"没有找到对应的列表和商品，请核对编号")
            display,target,_=displays[0]
            if target!=self.id:
                require(not self.has_uploads, "请先说明要给哪一笔补材料")
                self.focus(target)
            self.state["display"]=display
        if self.authorized_import:
            require(rawfiles.task == self.id, "附件授权与当前记录不一致，请重新选择",409)
        uploads = list(rawfiles)
        for f in files:
            path = Path(f).expanduser()
            uploads.append((path.name, read_granted(path)))
        prepared = getattr(rawfiles,'prepared',[])
        for name, raw in ([] if prepared else expand(uploads)):
            self.check()
            self.emit("progress", f"正在本地解析第 {len(prepared)+1} 份材料")
            doc=self.store.prepare_document(name,raw)
            if doc[2] in self.vision_files and doc[3].get("method")!="手动核对":
                from .vision import supplement
                supplement(doc,(self.state.get("reported_purchase") or {}).get("reported_paid_cents"))
            prepared.append(doc)
        if prepared and not self.resumed and not self.authorized_import:
            documents = [d[3] for d in prepared]
            other = self.store.db.execute(
                """SELECT 1 FROM cases WHERE id<>? AND (purchase IS NOT NULL
                   OR order_records!='[]' OR invoices!='[]' OR payment_records!='[]') LIMIT 1""",
                (self.id,)).fetchone()
            shopping = (self.state.get("query") and not self.state["docs"]
                        and not self.state.get("reported_purchase"))
            decision = None
            if other or shopping:
                if shopping and not other and text.strip() == "核对凭证":
                    # A bare file is not a purchase declaration for an unbought product.
                    self.focus(0)
                else:
                    decision = self.preflight(text, documents)
            elif text.strip() == "核对凭证":
                suggestion = match_attachment(self.store.db, documents)
                if suggestion and not suggestion["can_resume"]:
                    decision = suggestion
            if self.resumed or self.changed_case:
                n = None
            if decision:
                answer=self.show_choices(decision)
                self.checkpoint()
                self.store.archive(self.id,text,answer,self.cards,session_id=self.session_id)
                return answer
        s=self.state
        self.policy_day=today()
        asks_policy=re.search("规定|政策|制度|能报|开票|发票呢|当时|按这个|哪条|现行|标准|条款|可否报销",text)
        follow_policy=s.get("policy_signature") and (DATE.search(text) or re.search("现在呢|今天呢|当时呢|按刚才|这条",text))
        if asks_policy or follow_policy:
            self.policy_day=query_day(text,s.get("policy_as_of") if s.get("policy_pinned") else None)
        self.policy_pinned=bool(self.policy_day!=today() or DATE.search(text))
        self.policy_followup=bool(follow_policy and not asks_policy)

        if self.resumed or files or rawfiles:
            self.activate("报销", "恢复历史事项" if self.resumed else "本事项附件")
        elif s["agent"]:
            self.activate(s["agent"], "沿用事项")
        else:
            self.activate("采购", "默认接待")
        if n is not None:
            items=self.store.products(self.id,s["display"])
            require(1<=n<=len(items),"当前列表没有这个序号，请告诉我商品名称。")
        source = "邮箱" if self.authorized_import and rawfiles.mail_keys else "本地上传"
        # Commit the whole selection and its import markers, or neither.
        with sessions.transaction(self.store.db):
            ids = [self.store.save_document(doc, source) for doc in prepared]
            require(expense_type is None or expense_type in CATEGORIES,"未知费用类别")
            if expense_type:
                s["category"]=expense_type
                s["category_locked"]=True
            elif not s.get("category_locked") and not s["docs"] and not s.get("reported_purchase"):
                s["category"]=category(text,s["category"])
            if s["pending"] != text:
                s.pop("handoff_context",None)
            elif s.get("handoff_context"):
                self.read_only = bool(s["handoff_context"].get("read_only"))
                self.switched = True
            if isinstance(rawfiles, AuthorizedFiles):
                self.mail_keys = rawfiles.mail_keys
            s.pop("pending_confirmation",None)
            s["pending"]=text
            if set(ids)-set(s["docs"]):
                s["confirmed"]=[]
                s["docs"]=list(dict.fromkeys(s["docs"]+ids))
                s["status"]="待核对"
            self.checkpoint()
        reply=None
        try:
            # 序号只定位展示快照。是否选择或购买，交给有权限的工具调用。
            if n is not None:
                self.reference=items[n-1]
            if text.startswith(("记住：","记住:","请记住","记住我")):
                self.store.preference(re.sub(r"^(请)?记住[：:]?","",text))
                reply="已保存个人偏好，在设置中可以删除。"
            else:
                reply=run_turn(self,text)
            self.check()
            if ids and not any(k in ("verify","package") for k,_ in self.cards):
                report=self.report()
                s["status"]="待补充或核对" if report["issues"] else "可导出"
                self.cards.append(("verify",report))
            s=self.state
            # 直到本轮确定归属才写入标题，避免把切换指令留在原事项。
            s.setdefault("label",text[:48])
            if not self.read_only:
                s["history"] += [dict(role="user",content=text), dict(role="assistant",content=reply)]
            s["pending"]=""
            s.pop("handoff_context",None)
            reply=guards.output(reply)
            # Publish only the final answer, after both SKU verification and redaction.
            self.emit("delta",reply)
            if s.get("history") and s["history"][-1].get("role")=="assistant" and not self.read_only:
                s["history"][-1]["content"]=reply
            return reply
        finally:
            self.reference=None
            self.checkpoint()
            if reply is not None and not self.state["pending"]:
                if (self.store.interactive and not self.state.get("registered") and self.state["docs"]
                        and not self.proposal and (ids or re.search("建档|登记|核对|报销|导出",text))):
                    title=self.state.get("case_title") or self.state.get("label") or self.state["category"]+"报销"
                    self.proposal=("register",dict(title=title[:70]))
                if self.proposal:
                    confirmations.propose(self,*self.proposal)
                safe=[(k,d) for k,d in self.cards if k not in ("mail","files")]
                self.store.archive(self.id,text,reply,safe,session_id=self.session_id)
