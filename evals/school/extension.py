"""Exploratory follow-up on the same labels. Never report this as a new hold-out."""
from .bench import CACHE,HERE,RUN,kb,os,json,score,mean,data


def main():
    os.environ.setdefault("LAB_MODEL_CACHE",str(CACHE))
    docs,questions=data()
    test=[q for q in questions if q['split']=="test"]
    alt=(HERE/"paraphrase.txt").read_text().splitlines()
    paired=[dict(q,query=other) for q,other in zip(test,alt,strict=True)]
    result=[]
    for size,ov,title in [(360,0,False),(360,72,False),(360,72,True),(192,0,False)]:
        cfg=dict(size=size,overlap=ov,boundary=True,title=title,model="bge",method="dense",link_slides=True)
        row=dict(config=cfg)
        for key,group in [("original",test),("paired",paired)]:
            stats=[score(kb.search(docs,q["query"],cfg,5),q) for q in group]
            row[key]=mean(stats)
        result.append(row)
        print(size,ov,title,row["original"]["recall3"],row["paired"]["recall3"],flush=True)
    (RUN/"extension.json").write_text(json.dumps(result,indent=1))


if __name__=="__main__": main()
