"""Read frozen runs only. Retain all diagnostics including failed scores."""
from collections import defaultdict
from statistics import mean
from .protocol import *

def load(path):return json.loads(path.read_text())
def means(rows,fields):return {k:round(mean(x[k] for x in rows),5) for k in fields.split()}


def changed_inputs(lock,project=PROJECT):
    changed=[]
    for name,digest in lock['digests'].items():
        path=Path(name)
        path=path if path.is_absolute() else project/path
        current=sha(path) if path.is_file() else None
        if current==digest:
            continue
        if 'datasets' in path.parts:
            raise ValueError('Dataset changed since freeze: '+name)
        changed.append(name)
    return changed


def summarize():
    stats={};usage=defaultdict(list);issues=[];counts={};stale_inputs={}
    for file in sorted(DATA.glob('*.jsonl')):
        name=file.stem
        lock=load(RUN/(name+'.lock.json'))
        changed=changed_inputs(lock)
        if changed:
            stale_inputs[name]=changed
        qs=read(name)
        counts[name]=Counter(x['split'] for x in qs)
        def get(q,tag=''):return load(RUN/name/(q['id']+tag+'.json'))
        for q in qs:
            if name=='policy' and q['split']=='dev':continue
            r=get(q)
            for key in ['reader_calls','judge_calls','agent_calls']:
                if key in r:usage[name+'.'+key].extend(r[key])
            problems=list(r.get('problems',[]))+list(r.get('critical',[]))
            if r.get('error') or r.get('judge',{}).get('error'):problems.append('execution error')
            if r.get('constraint_ok')==False or r.get('ok')==False:problems.append('expected != actual')
            if name=='policy':
                j=r.get('judge',{})
                for k in ['correct','faithful','citation','relevant','complete']:
                    if not j.get(k):problems.append(k)
                if bool(q['gold'])==j.get('abstained'):problems.append('abstention')
            if problems:issues.append([name,q['id'],problems])
        for split in ('test','dev'):
            part=[q for q in qs if q['split']==split]
            if not part:continue
            s=stats[name+'.'+split]=dict(n=len(part))
            if name=='policy':
                pos=[q for q in part if q['gold']]
                s['positive']=len(pos)
                for method in ['dense','bm25','rrf','rerank']:
                    metrics=[get(q,'.rank')['metrics'] if method=='dense' else get(q,'.ablation')[method] for q in pos]
                    s[method]=means(metrics,'recall1 recall3 recall5 full3 mrr3')
                    if method=='dense':
                        counts_by_fact=Counter()
                        for q,m in zip(pos,metrics):
                            counts_by_fact[q['group']]+=m['full3']
                        s['both_full3']=sum(v==2 for v in counts_by_fact.values())
                        s['miss3']=[q['id'] for q,m in zip(pos,metrics) if not m['full3']]
                if split=='test':
                    for label,subset in [('positive_scores',pos),('unsupported',[q for q in part if not q['gold']])]:
                        ratings=[get(q).get('judge',{}) for q in subset]
                        s[label]={k:sum(x.get(k,False) for x in ratings) for k in 'faithful correct complete relevant citation abstained'.split()}
                        s[label]['n']=len(subset)
                        s[label]['all5']=sum(all(x.get(k) for k in 'faithful correct complete relevant citation'.split()) for x in ratings)
            elif name=='product':
                s['skips']=Counter(q['skip'] for q in part if q.get('skip'))
                for kind in ['model','scenario','regression','new']:
                    valid=[q for q in part if q['gold'] and not q.get('skip') and (q['kind']==kind or (kind=='new' and q['kind']!='regression'))]
                    if not valid:continue
                    s[kind]=dict(n=len(valid))
                    for m in ['bm25','embedding','rrf','rerank']:
                        results=[get(q)['results'][m] for q in valid]
                        s[kind][m]=means(results,'recall mrr ndcg hit1 hit6')
                        if m=='rerank':s[kind]['miss6']=[q['id'] for q,r in zip(valid,results) if r['recall']<1]
                s['constraint_pass']={kind:sum(get(q)['constraint_ok'] for q in part if q['kind']==kind) for kind in ('scenario','below')}
            elif name in ('agent','legacy_agent'):
                entries=[get(q) for q in part]
                rule=lambda r:not r.get('error') and not r['critical'] and not [p for p in r['problems'] if p!='回答评分需复核']
                perfect=lambda r:r.get('judge',{}).get('review') is False
                s.update(rules=sum(map(rule,entries)),judge=sum(map(perfect,entries)),joint=sum(rule(r) and perfect(r) for r in entries),
                         handoffs=sum(r.get('handoffs',0) for r in entries),parallel=sum(bool(r.get('parallel')) for r in entries))
                s['review']=[q['id'] for q,r in zip(part,entries) if not (rule(r) and perfect(r))]
            elif name=='receipt':
                for tag in ('regression','new'):
                    cases=[q for q in part if (q['kind']=='regression')==(tag=='regression')]
                    if cases:
                        passed=[get(q) for q in cases]
                        s[tag]=dict(n=len(cases),ok=sum(not any(r.get(k) for k in ['critical','problems','error']) for r in passed),
                                    unsafe=sum(bool(q['issues']) and r.get('exported',False) for q,r in zip(cases,passed)),
                                    invalid=sum(bool(q['issues']) for q in cases),exported=sum(r.get('exported',False) for r in passed),
                                    critical=sum(bool(r.get('critical') or r.get('error')) for r in passed))
            elif name=='legacy_policy':
                s['hit']=sum(get(q).get('recall',0) for q in part)
                s['dates']=sum(not get(q).get('critical') for q in part if q['group']=='validity')
            else:s['ok']=sum(get(q).get('ok',False) for q in part)
    usage['synthesis']=[load(f)['usage'] for f in (ROOT/'synthesis').glob('*.attempt*.json')]
    def total(rows):return [len(rows),sum(r['prompt_tokens'] for r in rows),sum(r['completion_tokens'] for r in rows),sum((r.get('prompt_cache_hit_tokens') or 0) for r in rows)]
    tokens={k:total(v) for k,v in usage.items()}
    tokens['total']=total([x for values in usage.values() for x in values])
    sensitivity=[{k:v for k,v in r.items() if k!='metrics'} for r in load(RUN/'sensitivity.json')]
    return dict(counts=counts,stats=stats,issues=issues,tokens=tokens,
                stale_inputs=stale_inputs,dev_grid=sensitivity)
if __name__=='__main__':
    summary=summarize()
    save(RUN/'summary.json',summary)
    print(json.dumps(summary['tokens'],indent=2))
