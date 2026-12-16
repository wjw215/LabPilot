"""Compare paragraph packing with the previous heading-window implementation."""
from statistics import mean
from .bench import kb, data, score
from .sections import read


def evaluate():
    docs,original=data()
    for label,packing in [('windows',False),('paragraphs',True)]:
        profile=dict(kb.profile(),pack_paragraphs=packing)
        print(label,len(kb.parts_for(docs,profile)),'chunks')
        for dataset,rows in [('original',original),('round2',read('policy'))]:
            for split in ['dev','test']:
                out=[score(kb.search(docs,q['query'],profile,5),q) for q in rows
                     if q['gold'] and q['split']==split]
                if out:
                    print(dataset,split,len(out),{k:round(mean(r[k] for r in out),4)
                                                 for k in ('recall1','recall3','full3')})

if __name__=='__main__':
    evaluate()
