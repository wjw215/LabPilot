"""Single-use, file-disjoint audit. Never add this archival edition to active policy retrieval."""
import json
import os
from pathlib import Path
from .bench import RUN, HERE, CACHE, OUT, kb, digest, mean, score


def main():
    root=HERE.parents[1]
    lock=json.loads((RUN/'frozen.json').read_text())
    for name,sha in lock['files'].items():
        if digest((root/name).read_bytes())!=sha:
            raise ValueError("frozen code changed: "+name)
    source=OUT.parent/'raw'/'ecnu-8.pdf'
    assert digest(source.read_bytes())==lock['reserved_source']
    pages=[''.join(x.split()) for x in source.with_suffix(".txt").read_text().split("\f")]
    assert sum(bool(x) for x in pages)==115
    doc=dict(title="2018 historical archive",text="\f".join(pages),version=lock["reserved_source"][:12])
    rows=[]
    qfile=HERE/"archive.tsv"
    for line in qfile.read_text().splitlines():
        p,q,anchor=line.split("\t")
        assert anchor in pages[int(p)-1],p
        rows.append(dict(query=q,gold=[(doc["title"],int(p),anchor)]))
    assert len(rows)==len({x['query'] for x in rows})==24
    os.environ.setdefault("LAB_MODEL_CACHE",str(CACHE))
    config=lock['config']
    out=RUN/'archive-once.json'
    with (RUN/"archive-lock.json").open("x") as f:
        json.dump(dict(questions=digest(qfile.read_bytes()),text=digest(source.with_suffix(".txt").read_bytes()),
                       runner=digest(Path(__file__).read_bytes()),frozen=digest((RUN/"frozen.json").read_bytes())),f)
    for row in rows:
        hits=kb.search([doc],row["query"],config,5)
        row["stats"]=score(hits,row)
        row["locations"]=[(x['page'],x['offset']) for x in hits]
    summary=mean([r["stats"] for r in rows])
    with out.open("x") as f:
        json.dump(dict(summary=summary,rows=rows),f,ensure_ascii=False,indent=1)
    print(summary)


if __name__=="__main__": main()
