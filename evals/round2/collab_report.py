"""Aggregate paired live runs, keeping repeated observations of one case together."""
import csv
import json
import sys
from pathlib import Path
from statistics import mean, median
from math import ceil
from collections import Counter
from itertools import product

root=Path(sys.argv[1])
data=[json.loads(p.read_text()) for p in sorted((root/'collab').glob('*.json'))]
assert len(data)==108, len(data)
out=['# LabPilot 跨角色协作对照评测','',
     '同一组 18 个合成场景，每版运行 3 次，配对执行，交替先后顺序，5 路并发。业务模型 deepseek-flash，未调用 LLM 裁判。前 15 题考察协作，后 3 题只读对照。','',
     '旧版使用此前保存的单图角色切换复原代码，新版使用双图移交。共用业务代码、模型、工具、提示词和每轮 6 次决策上限。每次使用独立临时数据库。','',
     '## 业务完成数','','|场景|单图|双图|两版都通过|仅单图|仅双图|两版都未通过|','|---|---:|---:|---:|---:|---:|---:|']
groups=list(dict.fromkeys(d['group'] for d in data))
pairs={}
rows=[]
for d in data:
    ts=d['turns']
    actions=[k for t in ts for _,k in t['tools']]
    calls=d['calls']
    assert calls and all(isinstance(c['prompt_tokens'],int) and isinstance(c['completion_tokens'],int) for c in calls)
    r={k:d[k] for k in ['id','rep','version','group','passed']}
    r.update(issues='、'.join(d['problems']),tools=' / '.join(' '.join(b for a,b in t['tools']) for t in ts),
             handoffs=actions.count('handoff'),calls=len(calls),tokens=sum(c['prompt_tokens']+c['completion_tokens'] for c in calls),
             seconds=sum(t['seconds'] for t in ts),turns=len(ts),error=any(t['error'] for t in ts),first=calls[0]['digest'])
    rows.append(r)
    pairs.setdefault((r['id'],r['rep']),{})[r['version']]=r
assert len(pairs)==54
with (root/'cases.csv').open('w',encoding='utf-8-sig',newline='') as f:
    w=csv.DictWriter(f,fieldnames=rows[0])
    w.writeheader()
    w.writerows(rows)
allpairs=[(v['before'],v['after']) for v in pairs.values()]
main=[(a,b) for a,b in allpairs if a['group']!='只读对照']
for name,ps in [(g,[(a,b) for a,b in allpairs if a['group']==g]) for g in groups]+[('协作合计',main),('含对照',allpairs)]:
    c=Counter((a['passed'],b['passed']) for a,b in ps)
    out.append(f"|{name}|{sum(a['passed'] for a,b in ps)}/{len(ps)}|{sum(b['passed'] for a,b in ps)}/{len(ps)}|{c[1,1]}|{c[1,0]}|{c[0,1]}|{c[0,0]}|")
diff=[sum(b['passed']-a['passed'] for a,b in main if a['id']==k) for k in sorted({a['id'] for a,b in main})]
p=mean(abs(sum(v*s for v,s in zip(diff,signs)))>=abs(sum(diff)) for signs in product([-1,1],repeat=len(diff)))
out+=['',f"以题目为单位汇总 3 次成绩，双图领先 {sum(i>0 for i in diff)} 题，持平 {diff.count(0)} 题，落后 {sum(i<0 for i in diff)} 题。按题成组交换版本标签的双侧置换检验 p = {p:.3f}，仅作探索。相似题共享模板，不能视为独立用户样本。", '',
      f"首个模型请求的消息和工具摘要相同的配对有 {sum(a['first']==b['first'] for a,b in allpairs)}/54。首个请求相同不保证后续生成相同。",'',
      '## 资源与流程','','|范围|版本|调用数|总 Token|每任务 Token|平均秒/轮|P50|P95|触发 handoff 的任务|异常中断|','|---|---|---:|---:|---:|---:|---:|---:|---:|---:|']
for name,ps in [('协作',main),('全部',allpairs),('双方成功的协作',[(a,b) for a,b in main if a['passed'] and b['passed']])]:
    for i,v in enumerate(['单图','双图']):
        part=[pair[i] for pair in ps]
        if not part:continue
        keys={(r['id'],r['rep'],r['version']) for r in part}
        times=sorted(t['seconds'] for d in data if (d['id'],d['rep'],d['version']) in keys for t in d['turns'])
        tokens=sum(r['tokens'] for r in part)
        out.append(f"|{name}|{v}|{sum(r['calls'] for r in part)}|{tokens:,}|{tokens/len(part):,.0f}|{mean(times):.2f}|{median(times):.2f}|{times[ceil(.95*len(times))-1]:.2f}|{sum(r['handoffs']>0 for r in part)}/{len(part)}|{sum(r['error'] for r in part)}|")
out+=['','计时从调用 Runtime.turn 到返回或异常，包含工具和网络。Token 为 API 返回的输入加输出，含缓存命中。异常计失败，提前停止的任务可能消耗更少。','',
      '## 逐题结果','','✓ 表示通过，× 表示未完成。三列按重复顺序排列。','','|任务|类型|单图三次|双图三次|','|---|---|---|---|']
for k in sorted({a['id'] for a,b in allpairs}):
    ps=[pair for pair in allpairs if pair[0]['id']==k]
    marks=[' '.join('✓' if pair[i]['passed'] else '×' for pair in ps) for i in range(2)]
    out.append(f"|{k}|{ps[0][0]['group']}|{marks[0]}|{marks[1]}|")
for v in ['before','after']:
    part=[d for d in data if d['version']==v]
    print(v,Counter(x for d in part for x in d['problems']),[sum(d['passed'] for d in part if d['rep']==i and d['group']!='只读对照') for i in [1,2,3]])
(root/'report.md').write_text('\n'.join(out)+'\n')
