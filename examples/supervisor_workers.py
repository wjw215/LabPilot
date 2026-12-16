"""独立演示。用固定的意图识别结果代替模型，无需密钥或数据库。"""
import asyncio


async def worker(role, case_id, goal, memory):
    history = memory.setdefault((role, case_id), [])
    print(f"  开始 {role} / {case_id}，已有 {len(history)} 条记录")
    await asyncio.sleep(0.05)  # 模拟工具等待，便于看到两项任务先后启动
    history.append(goal)
    return f"{role} / {case_id} 已处理「{goal}」"


async def demo():
    # 每一项模拟一次用户输入。None 表示当前 Worker 判断为本任务的追问。
    turns = [
        ("挑一把键盘", [("采购", "键盘", "挑一把键盘")]),
        ("换成无线的", None),
        ("键盘预算降到三百，同时核对鼠标发票", [
            ("采购", "键盘", "预算降到三百"), ("报销", "鼠标", "核对发票"),
        ]),
        ("鼠标还缺哪些材料？", [("报销", "鼠标", "查缺件")]),
    ]
    active = None
    memory = {}
    for text, plan in turns:
        print(f"用户：{text}")
        if active and plan is None:
            print("  由当前 Worker 直接接待")
            print(await worker(*active, text, memory))
            continue
        if active:
            print("  当前 Worker 交回请求")
        print("  Supervisor 分派")
        # 只并行执行互相独立的事项。同一事项的依赖步骤在 Worker 内顺序执行。
        assert len({case_id for _, case_id, _ in plan}) == len(plan)
        results = await asyncio.gather(*(worker(*job, memory) for job in plan))
        print(*results, sep="\n")
        active = plan[0][:2] if len(plan) == 1 else None


if __name__ == "__main__":
    asyncio.run(demo())
