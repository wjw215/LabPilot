"""Describe parameter sensitivity on fixed questions. Does not select or write a deployment profile."""
from .bench import data,score,mean,RUN,kb,CACHE
import json,os
from labpilot.domain import search


def main():
    os.environ.setdefault("LAB_MODEL_CACHE",str(CACHE))
    rows,qs=data()
    held=[q for q in qs if q['split']=="test"]
    all_runs=json.loads((RUN/"dev.json").read_text())
    configs=[dict(size=n,overlap=o,boundary=b,title=t,model=m,method=k)
             for n,o,b,t,m,k in [
        (96,0,True,False,'bge','dense'),(96,19,True,False,'bge','dense'),
        (192,0,True,False,'bge','dense'),(192,38,True,False,'bge','dense'),
        (360,0,True,False,'bge','dense'),(360,72,True,False,'bge','dense'),
        (360,72,False,False,'bge','dense'),(360,72,True,True,'bge','dense'),
        (360,72,True,False,'mini','dense'),(360,72,True,False,'bge','bm25'),
        (360,72,True,False,'bge','rrf'),(360,72,True,False,'bge','rerank'),
        (420,60,False,False,'bge','rerank')]]
    group=[]
    for cfg in configs:
        row=next(row for row in all_runs if row["config"]==cfg)
        test=mean([score(kb.search(rows,q['query'],cfg,5),q) for q in held])
        group.append(dict(row,test=test))
        print(cfg,test['recall3'],flush=True)
    old=[]
    for q in held:
        hits=search(rows,q['query'],5)
        assert hits and all('rerank' in h for h in hits)
        old.append(score(hits,q))
    obj=dict(sensitivity=group,original=mean(old))
    (RUN/'compare.json').write_text(json.dumps(obj,ensure_ascii=False,indent=1))
    print('old',obj['original'])


if __name__=='__main__': main()
