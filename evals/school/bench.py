"""Select on dev only. Evaluate held-out queries after locking the configuration."""
from collections import defaultdict
import json
import statistics
from pathlib import Path
import os

from labpilot.local import school as kb
from labpilot.domain import digest
from .prepare import OUT

HERE=Path(__file__).parent
RUN=HERE.parent/"runs"/"school"
CACHE=HERE.parents[2]/'globex/.cache/retrieval-models'
DAY="2026-12-15"


def data():
    meta=kb.manifest(OUT)
    docs={m['id']:name for name,m in meta.items()}
    rows=[dict(title=name,version=digest((OUT/name).read_bytes())[:12],text=(OUT/name).read_text()) for name in sorted(meta)]
    for row in rows:
        source=meta[row['title']]
        for key in ('headings','paragraphs'):
            if key in source:
                row[key]=source[key]
    questions=[]
    for i,line in enumerate((HERE/'questions.tsv').read_text().splitlines(),1):
        split,q,targets=line.split("\t")
        gold=[]
        if targets!="-":
            for target in targets.split("|"):
                doc,page,phrase=target.split(":")
                name=docs[int(doc)]
                if phrase not in (OUT/name).read_text().split("\f")[int(page)-1]:
                    raise ValueError(f"stale label {i}")
                gold.append((name,int(page),phrase))
        questions.append(dict(id=i,split=split,query=q,gold=gold))
    return rows,questions


def contains_evidence(hit,page,phrase):
    if 'spans' not in hit:
        return hit['page']==page and phrase in hit['text']
    return any(span['page']==page and phrase in hit['text'][span['start']:span['end']]
               for span in hit['spans'])


def score(hits,q):
    ranks=[next((r for r,h in enumerate(hits[:5],1) if h["source"]==doc and contains_evidence(h,page,phrase)),999)
           for doc,page,phrase in q["gold"]]
    metrics={f"recall{k}":sum(r<=k for r in ranks)/len(ranks) for k in (1,3,5)}
    return dict(metrics,full3=int(max(ranks)<=3),mrr3=1/min(ranks) if min(ranks)<=3 else 0,
                chars3=sum(len(x["text"]) for x in hits[:3]))


def mean(rows):
    return {k:round(statistics.mean(d[k] for d in rows),6) for k in rows[0]}


def main():
    os.environ.setdefault("LAB_MODEL_CACHE",str(CACHE))
    RUN.mkdir(exist_ok=True,parents=True)
    rows,questions=data()
    dev=[q for q in questions if q["split"]=="dev"]
    test=[q for q in questions if q["split"]=="test"]
    queries=[q["query"] for q in dev]
    query_vectors={m:kb.embed(queries,m,queries=True) for m in ["bge","mini"]}
    grid=[]
    designs=[(size,ov,b) for size in (96,192,360) for ov in (0,size//5) for b in (False,True)]
    designs+=[(420,60,False)]
    for size,overlap,boundary in designs:
        parts=list(kb.chunks(rows,size,overlap,boundary))
        lex=[kb.sparse(parts,q) for q in queries]
        def add(method,lists,title=False,model="bge"):
            config=dict(size=size,overlap=overlap,boundary=boundary,title=title,model=model,method=method)
            stats=mean([score([parts[i] for i in idx],q) for idx,q in zip(lists,dev)])
            grid.append(dict(config=config,n=len(parts),dev=stats))
        add("bm25",lex)
        for title in (False,True):
            texts=kb.embedding_texts(parts,title)
            for m,v in query_vectors.items():
                similarities=v@kb.embed(texts,m).T
                dense=[sorted(range(len(parts)),key=lambda i:-sim[i])[:12] for sim in similarities]
                add("dense",dense,title,m)
                add("rrf",[kb.fuse(a,b) for a,b in zip(lex,dense)],title,m)
        print(size,overlap,boundary,flush=True)
    key=lambda r:tuple(r['dev'][k] for k in ('recall3','full3','mrr3'))+(-r['dev']['chars3'],-r['n'])
    best=max(grid,key=key)
    fused=max((x for x in grid if x['config']['method']=='rrf'),key=key)
    base=dict(kb.DEFAULT,size=420,overlap=60)
    def measure(config,group):
        records=[]
        for q in group:
            hits=kb.search(rows,q['query'],config,5)
            records.append(dict(id=q["id"],stats=score(hits,q),hits=hits))
        return mean([x['stats'] for x in records]),records
    for cfg in [dict(fused["config"],method="rerank"),base]:
        if not any(x["config"]==cfg for x in grid):
            stats,_=measure(cfg,dev)
            grid.append(dict(config=cfg,n=len(list(kb.chunks(rows,cfg["size"],cfg["overlap"],cfg["boundary"]))),dev=stats))
    best=max(grid,key=key)
    (RUN/"dev.json").write_text(json.dumps(sorted(grid,key=key,reverse=True),ensure_ascii=False,indent=1))
    (RUN/"selected.json").write_text(json.dumps(best,ensure_ascii=False,indent=1))
    print("locked",best,flush=True)
    results={}
    for label,cfg in [("selected",best["config"]),("baseline",base)]:
        stats,records=measure(cfg,test)
        results[label]=dict(config=cfg,stats=stats,records=records)
        print(label,stats,flush=True)
    (RUN/"heldout.json").write_text(json.dumps(results,ensure_ascii=False,indent=1))


if __name__=='__main__': main()
