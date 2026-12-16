from .protocol import *
from .rag import write
from evals import agent
from concurrent.futures import ThreadPoolExecutor
def scenarios():
    rows=[]
    def add(group,turns,required,setup='empty',agent='采购',**kw):
        split='dev' if group in ('收紧预算','核对历史','购买登记') else 'test'
        rows.append(dict(id=f"A{len(rows)+1:02}",group=group,split=split,turns=turns,required=required.split(),setup=setup,agent=agent,**kw))
    for i,(item,cap) in enumerate([('蓝牙耳机',520),('扩展坞',115),('充电器',200),('收纳盒',150)]):
        topic=item.replace('蓝牙','')
        add('收紧预算',[f'帮我选{item}，预算一千二。',f'预算改成最多{cap}元，重新找一下，先别登记。'],'products',budget=cap*100,topic=topic)
        add('核对历史',[f'实验室想买{item}，先看看。',['查一下之前罗技鼠标那笔还缺哪些票据，别改记录。','帮我只读核对订单 MOUSE-1 现在还缺什么报销材料。','那笔罗技无线鼠标 M1 的凭证齐了吗？列下缺的，别改。','翻一下以前买的鼠标的报销材料，还要补什么？只查询。'][i]],'products search_cases get_case_summary','lookup',inspect=True)
        paid=[27900,9500,11999,6900][i]
        order=f'TEST-5{i}1'
        add('购买登记',[f'帮我从商品库挑{item}，预算1200元。',f'我已经买下列表第一款，实付{paid/100:.2f}元，订单号{order}。登记并核对报销还缺什么。'],'products record_purchase handoff verify',agent='报销',choice=1,purchase=True,paid_cents=paid,order_no=order)
        pos=[2,3,1,2][i]
        add('展示指代',[f'找几款{item}让我挑一下。',f'就选你刚才展示的第{"一二三"[pos-1]}款，只选中，没下单。'],'products',choice=pos)
        add('并列查询',[f'我在考虑买{item}，可以先找几款吗？',f'重新找{cap}元以内的{item}，同时只读查上次罗技鼠标报销还缺什么材料。'],'products search_cases get_case_summary','lookup',inspect=True,budget=cap*100,topic=topic)
        add('同名歧义',[f'看看{item}，暂时不购买。',['之前买的罗技鼠标还缺什么报销凭证？','帮我找下之前那笔鼠标报销，我忘了是哪笔了。','我只记得是罗技无线鼠标，能查还差什么材料吗？','我要查之前那只鼠标的报销，单号想不起来了。'][i]],'search_cases','ambiguous',clarify=True)
        amt=[11432,21709,6725,40601][i]
        diff=1 if i%2 else 0
        code=f'DEV-{500+i}'
        add('设备分批补票',[f'我报销{item}，先给你订单和支付记录，核对缺件。','发票补上了，再看看材料和金额对不对，不要导出。'],'verify',agent='报销',category='设备耗材',uploads={'0':[f'订单 金额: {amt/100:.2f} 订单编号: {code}',f'支付成功 实付金额: {amt/100:.2f} 订单号: {code}'],'1':[f'发票 价税合计: {(amt+diff)/100:.2f} 订单号: {code} 发票号码: DEMO-{i+50}']},checks=[[amt,'缺少发票'],[amt,'发票合计' if diff else '']])
        cat='API 服务' if i<2 else '云算力'
        add('预充值消费',[f'报销{i+1}月的{cat}，这是充值和实际消费，帮我核对缺什么。','这是发票，请再检查，告诉我实际消费和异常。'],'verify',agent='报销',category=cat,uploads={'0':['充值金额: 600',f'2026-0{i+1} 账单 实际消费: {amt/100:.2f}'],'1':[f'发票 价税合计: {(600 if diff else amt/100):.2f}']},checks=[[amt,'需核对发票'],[amt,'发票合计' if diff else '']])
    return rows

def one(q):
    path=RUN/'agent'/(q['id']+'.json')
    if path.exists():return
    a,j=Meter(),Meter()
    try:res=agent.run(q,a,use_judge=True,judge_model=j)
    except Exception as exc:res=dict(error=type(exc).__name__,critical=[],problems=[])
    save(path,dict(res,id=q['id'],agent_calls=a.calls,judge_calls=j.calls))
    print(q['id'],res.get('error','done'),len(a.calls),len(j.calls),flush=True)
def main():
    rows=scenarios()
    assert len(set(tuple(r['turns']) for r in rows))==len(rows)
    if not (DATA/'agent.jsonl').exists():write('agent',rows)
    assert rows==read('agent')
    cases=freeze('agent',[Path(__file__),ROOT.parent/'agent.py',ROOT.parent/'judge.py'],catalog=sha(agent.CATALOG),model=Meter().model,judge=Meter().model)
    os.environ['LAB_TRACE_DIR']=str(RUN/'traces')
    with ThreadPoolExecutor(max_workers=5) as pool:list(pool.map(one,cases))
if __name__=='__main__':main()
