"""Development questions only. Diagnostic sweep with consistent adjacent-slide expansion."""
from .protocol import *
from evals.school.bench import kb,OUT,data,score,mean
def main():
    docs,_=data()
    dev=[q for q in read('policy') if q['split']=='dev' and q['gold']]
    assert sha(DATA/'policy.jsonl')==json.loads((RUN/'policy.lock.json').read_text())['digests']['evals/round2/datasets/policy.jsonl']
    target=RUN/'sensitivity.json'
    if target.exists():return
    results=[]
    for model in ('bge','mini'):
        queries=kb.embed([q['query'] for q in dev],model,queries=True)
        for size in (96,192,360):
            for overlap in (0,size//5):
                parts=list(kb.chunks(docs,size,overlap,True))
                sims=queries@kb.embed(kb.embedding_texts(parts,False),model).T
                metrics={}
                for q,sim in zip(dev,sims):
                    ids=sorted(range(len(parts)),key=lambda i:-sim[i])[:12]
                    metrics[q['id']]=score([parts[i] for i in kb.expand_slides(parts,ids)[:5]],q)
                results.append(dict(model=model,size=size,overlap=overlap,chunks=len(parts),metrics=metrics,mean=mean(list(metrics.values()))))
                print(model,size,overlap,flush=True)
    save(target,results)
if __name__=='__main__':main()
