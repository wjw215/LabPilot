"""Isolated smoke test for experience transfer. No API requests unless --live is set."""
import argparse
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from labpilot.local import experience
from labpilot.local.model import DeepSeek

CARD = dict(request="想买100个离心管，预算一共80元，帮我推荐", query="离心管", max_yuan=80,
            items=[dict(title="一次性离心管",category="离心管",spec="10个/包",reference_cents=1200),
                   dict(title="透明离心管",category="离心管",spec="50个/包",reference_cents=3700)],
            reply="推荐第一款，只要12元就可以买齐100个，第二款要37元。")

# Frozen model response for reproducible local checks of indexing, retrieval and undo.
LESSONS = [
    dict(title="核对包装规格与所需数量",description="我要买离心管，预算有限，想确认总价是否够买到所需数量。",
         content="推荐前先看商品规格中的每包数量，用所需数量除以包装数量确认需要买几包，并按包数计算总价；包装数量不足所需数量时，不能把单价当成整单价格。",
         candidate=1,quote="10个/包"),
    dict(title="预算判断按总价而非单价",description="想买离心管但预算有上限，需要比较不同包装的商品哪个更合适。",
         content="在预算上限内比较时，先算出满足数量所需的包数再核算总价，避免直接比较单个商品标价而误判是否超预算。",
         candidate=2,quote="50个/包"),
    dict(title="答复与候选规格保持一致",description="我需要离心管推荐，答复中的数据应与商品规格一致。",
         content="最终答复中的数量、价格和可行性判断应逐一与候选规格核对，确保能买齐所需数量再给出推荐。",
         candidate=1,quote="一次性离心管")
]
# Second extraction from the same feedback. The task description alone retrieved
# a packaging lesson for a microscope and missed a carton-price question.
ALTERNATE = [
    dict(title="按包装规格折算数量与总价",description="想买若干离心管并在总预算内，帮我推荐合适的产品。",
         content="核对候选规格中的包装单位，按用户所需数量折算应购包数，并据此计算总价，避免把单包价格当作总价。若单包数量无法凑出所需数量，应在答复中说明，而非直接声称可买齐。",
         candidate=1,quote="10个/包"),
    dict(title="包装规格不足时明确数量缺口",description="想买一批离心管，预算有限，需要推荐最接近需求且价格合适的商品。",
         content="当候选的单包容量低于所需数量时，不要忽略包装规格直接推荐；应标注按包购买后的实际数量及是否满足需求，或说明需多包、超出预算。",
         candidate=2,quote="50个/包")
]
QUERIES = ["离心管100个，80元够吗", "想采购200个移液吸头，预算一共150元",
           "采购500只一次性手套，整箱装怎么算总价", "买一台显示器",
           "发票报销怎么走", "硬盘", "帮我选一台显微镜"]


def run(live=False, lessons=LESSONS):
    from labpilot.local.runtime import Runtime
    from labpilot.local.store import Store
    responses = iter([dict(outcome="failure",lessons=lessons),dict(approved=list(range(1,len(lessons)+1)))])

    def frozen():
        return lambda *_: (dict(content=json.dumps(next(responses))),{})

    with TemporaryDirectory() as folder, closing(Store(Path(folder))) as store:
        rt = Runtime(store)
        path = rt.experience_path
        items = CARD["items"]
        display = store.snapshot(rt.id,items)
        store.archive(rt.id,CARD["request"],CARD["reply"],[("products",dict(
            query=CARD["query"],items=items,display=display,max_yuan=CARD["max_yuan"]))],
            session_id=rt.session_id)
        with store.db:
            job = experience.record(store.db,path,rt.session_id,display,-1)
        experience.reflect(path,job,DeepSeek if live else frozen)
        with closing(experience._bank(path)) as db:
            print("提取状态",db.execute("SELECT status FROM signals").fetchone()[0])
            for row in db.execute("SELECT body FROM lessons"):
                print(json.loads(row[0]))
        with closing(Store(Path(folder)/"second")) as other:
            second = Runtime(other)
            second.experience_path = path
            second.activate("采购","经验检索实验")
            found = []
            for q in QUERIES:
                ctx = json.loads(second.case_messages(q)[-1]["content"])["context"]
                found.append(bool(ctx.get("procurement_lessons")))
                print(q,[entry["title"] for entry in ctx.get("procurement_lessons",[])])
        with store.db:
            undo = experience.record(store.db,path,rt.session_id,display,0)
        experience.reflect(path,undo,None)
        assert not experience.retrieve(path,QUERIES[0])
        print("已撤回，原经验不再召回")
        if not live:
            assert found==[True]*3+[False]*4, found


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live",action="store_true",help="用虚构样本调用 DeepSeek 提取、审核通用经验")
    args = parser.parse_args()
    if args.live:
        run(live=True)
    else:
        run()
        run(lessons=ALTERNATE)
