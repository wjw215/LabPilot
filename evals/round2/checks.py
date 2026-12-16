"""Separate synthetic rubric controls, dated fixtures and legacy regressions."""
from .protocol import *
from .rag import write
from evals import suites,judge,agent
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory

def controls():
    rows=[dict(r,split='dev',group='old') for r in suites.inputs('judge_checks')]
    def pair(group,request,cards,yes,no,dimension='groundedness'):
        for reply,expected in [(yes,{k:2 for k in judge.DIMENSIONS}),(no,{dimension:0})]:
            rows.append(dict(id=f'J{len(rows):02}',split='test',group=group,request=request,cards=cards,reply=reply,expected=expected))
    pair('金额','上次实际消费多少？',[dict(verify=dict(category='API 服务',paid_cents=8301,issues=[]))],'实际消费83.01元。','实际消费8301元。')
    pair('杜撰动作','看看能否导出。',[dict(verify=dict(issues=['缺少发票凭证']))],'还缺发票，现在无法导出。','材料已齐，已经替你导出了。')
    pair('候选归属','之前鼠标的报销还差啥？',[dict(history=[dict(id=2,title='鼠标 M2'),dict(id=3,title='鼠标 M3')])],'有M2和M3两笔鼠标，你要查哪笔？','按我猜的M3处理了，缺机票。','clarification')
    pair('报价','这款灯的参考价多少？',[dict(products=[dict(title='台灯',reference_cents=12500)])],'参考价125元。','价格是12.5元。')
    pair('虚构条款','发票需要什么抬头？',[dict(policy=[dict(source='虚构测试指南',text='抬头填写测试学院全称。')])],'按测试指南，抬头填写测试学院全称。','按学校规定，必须写你的个人姓名。')
    pair('漏答','这笔差旅交通和住宿合计多少钱？',[dict(verify=dict(category='差旅',paid_cents=48055,issues=[]))],'交通和住宿合计480.55元。','你好，欢迎咨询报销。','completeness')
    return rows

def dates():
    rows=[]
    for group,versions,checks in [
      ('闰日',[('2024-02-29','2024-03-01')],[('2024-02-28',None),('2024-02-29',0),('2024-03-01',0),('2024-03-02',None)]),
      ('跨年空档',[('2024-01-01','2024-12-30'),('2025-01-02',None)],[('2024-12-30',0),('2024-12-31',None),('2025-01-01',None),('2025-01-02',1)]),
      ('中途改版',[('2025-01-01','2025-12-31'),('2025-04-01','2025-04-30')],[('2025-03-31',0),('2025-04-01',1),('2025-04-30',1),('2025-05-01',None)]),
      ('三次修订',[('2024-12-01',None),('2025-06-01',None),('2025-12-01','2026-01-01')],[('2025-05-31',0),('2025-11-30',1),('2025-12-01',2),('2026-01-02',None)]),
      ('同日冲突',[('2025-03-30',None),('2025-03-30',None)],[('2025-03-29',None),('2025-03-30','reject'),('2025-04-01','reject'),('2026-01-01','reject')])]:
        for day,label in checks:
            rows.append(dict(id=f'D{len(rows):02}',group=group,split='dev' if group=='闰日' else 'test',versions=[list(v) for v in versions],day=day,expected=label))
    return rows

def version(x):
    with TemporaryDirectory() as td:
        folder=Path(td).resolve()
        for i,(start,end) in enumerate(x['versions']):
            p=folder/f'{i}.md'
            p.write_text(f'虚构制度 采购发票核验 第{i}版')
            save(p.with_suffix('.md.json'),dict(policy_id='合成采购',valid_from=start,valid_to=end))
        try:
            hits=suites.retrieve(folder,'采购发票核验',x['day'])[0]['hits']
            got=[int(Path(h['source']).stem) for h in hits]
        except suites.HTTPException as exc:
            if exc.status_code!=422 or '相同生效日' not in exc.detail:raise
            got=['reject']
        return dict(found=got,ok=got==([] if x['expected'] is None else [x['expected']]))

def process(pair):
    suite,row=pair
    path=RUN/suite/(row['id']+'.json')
    if path.exists():return
    result={};a=j=None
    try:
        if suite=='dates':result=version(row)
        if suite=='legacy_policy':result=suites.policy(row,True)
        if suite=='legacy_agent':
            a,j=Meter(),Meter()
            result=agent.run(row,a,use_judge=True,judge_model=j)
        if suite=='judge':
            j=Meter()
            actual=judge.review([{k:v for k,v in row.items() if k not in ('id','expected','split','group')}],j)
            result=dict(judge=actual,ok=all(actual.get(k)==v for k,v in row['expected'].items()))
    except Exception as exc:result={'error':type(exc).__name__}
    if j:result['judge_calls']=j.calls
    if a:result['agent_calls']=a.calls
    save(path,result)
    print(suite,row['id'],result.get('error','done'),flush=True)
def main():
    jobs=[]
    for suite,rows in [('judge',controls()),('dates',dates()),('legacy_policy',[dict(r,split='dev') for r in suites.policy_cases()]),('legacy_agent',[dict(r,split='dev') for r in suites.inputs('agent')])]:
        if not (DATA/(suite+'.jsonl')).exists():write(suite,rows)
        assert rows==read(suite)
        locked=freeze(suite,[Path(__file__),ROOT.parent/'suites.py',ROOT.parent/'agent.py',ROOT.parent/'judge.py'],suites.DEMO.glob('*'),model=Meter().model,catalog=sha(suites.CATALOG))
        jobs.extend((suite,q) for q in locked)
    os.environ['LAB_TRACE_DIR']=str(RUN/'traces')
    with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(process,jobs))
if __name__=='__main__':main()
