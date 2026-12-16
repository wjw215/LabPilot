"""Additional paired stress test. Shares labels with held-out questions; not an independent test set."""
from .bench import kb,os,CACHE,HERE,RUN,data,json,score,mean

def main():
    os.environ.setdefault("LAB_MODEL_CACHE",str(CACHE))
    docs,questions=data()
    alt=(HERE/"paraphrase.txt").read_text().splitlines()
    paired=[dict(q,query=other) for q,other in zip([q for q in questions if q["split"]=="test"],alt,strict=True)]
    stats=json.loads((RUN/"compare.json").read_text())
    outputs=[]
    for setting in stats["sensitivity"]:
        cfg=setting['config']
        if not (cfg['size']==360 and cfg['boundary'] and cfg['overlap']==72 and not cfg['title'] or cfg["size"]==420):
            continue
        records=[]
        for q in paired:
            hits=kb.search(docs,q["query"],cfg,5)
            records.append(dict(id=q["id"],stats=score(hits,q)))
        result=mean([r['stats'] for r in records])
        outputs.append(dict(config=cfg,paired=result,records=records))
        print(cfg["model"],cfg["method"],cfg["size"],result,flush=True)
    (RUN/"paired.json").write_text(json.dumps(outputs,ensure_ascii=False,indent=1))


if __name__=="__main__": main()
