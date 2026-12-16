"""Compare the default guard, raw ranking and DeepSeek tool arguments on the same inputs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from statistics import mean
from . import suites
from .legacy_sku import products as p
from .legacy_sku.fixtures import Products, product_cases, DESCRIPTION
from labpilot.local.model import DeepSeek

PARAPHRASES = {
    'lab-01':'两百以内，电脑用的不用插线的鼠标',
    'lab-02':'想买按键没声的鼠标，最多一千一',
    'lab-06':'五百以内，能用蓝牙连手机的耳机',
    'lab-07':'六百以内，耳机要能降噪',
    'lab-09':'四百以内的充电器，功率要六十五瓦',
    'lab-12':'相机卡接电脑用的读卡设备，最多七十九块',
}


def cases():
    for row,offers in product_cases():
        if row.get('skip'):
            continue
        yield row,offers
        if row['id'] in PARAPHRASES:
            yield dict(row,query=PARAPHRASES[row['id']],id='para-'+row['id']),offers


def extract(row):
    model=DeepSeek()
    tools=[dict(type="function",function=dict(name="products",description=DESCRIPTION,
                                               parameters=Products.model_json_schema()))]
    query=row['query']
    if row['budget'] is not None:
        query+=f"（预算上限{row['budget']}元）"
    msg,usage=model([dict(role='system',content='请调用products查找商品。'+tools[0]['function']['description']),
                     dict(role='user',content=query)],tools)
    call,=msg['tool_calls']
    args=Products.model_validate_json(call['function']['arguments'])
    return dict(args=args.model_dump(),model=model.model,usage=usage)


def main():
    cli=argparse.ArgumentParser()
    cli.add_argument('out',type=Path)
    cli.add_argument('mode',choices=['extract','A','B','C'])
    opt=cli.parse_args()
    out=opt.out/opt.mode
    out.mkdir(parents=True,exist_ok=True)
    def one(case):
        row,offers=case
        path=out/(row['id']+'.json')
        if not path.exists():
            if opt.mode=='extract':
                record=extract(row)
            else:
                args=Products(query=row['query'],max_yuan=row['budget'])
                if opt.mode=='C':
                    args=Products(**json.loads((opt.out/'extract'/path.name).read_text())['args'])
                hits=p.catalog_search(suites.CATALOG,*args.search_args(),legacy_filter=opt.mode=='A')
                info=getattr(hits,'diagnostics',{})
                if info.get('eligible') and not (info.get('dense') and info.get('reranked')):
                    raise RuntimeError(info)
                found=[h['product'] for h in hits]
                gold=row['gold']
                invalid=any(offers.get(h['sku'])!=(h['product'],h['reference_cents']) or
                    (row['budget'] is not None and h['reference_cents']>round(row['budget']*100)) for h in hits)
                record=dict(id=row['id'],args=args.model_dump(),found=found,gold=gold,invalid=invalid,
                    recall=suites.scores(found,gold,6)['recall'] if gold else None)
            path.write_text(json.dumps(record,ensure_ascii=False))
        return json.loads(path.read_text())
    if opt.mode=='extract':
        with ThreadPoolExecutor(4) as pool:
            rows=list(pool.map(one,cases()))
    else:
        rows=list(map(one,cases()))
    if opt.mode=='extract':
        print(len(rows),'extracted')
        return
    for para in [False,True]:
        group=[r for r in rows if r['id'].startswith('para-')==para]
        pos=[r for r in group if r['gold']]
        neg=[r for r in group if not r['gold']]
        lab=[r for r in group if r['id'].startswith('lab-')]
        if lab:
            print(opt.mode,'budget cases with unlabelled candidates',
                  sum(bool(set(r['found'])-set(r['gold'])) for r in lab),'of',len(lab))
        print(opt.mode,'paraphrase' if para else 'original',len(group),'recall',mean(r['recall'] for r in pos),
              'invalid',sum(r['invalid'] for r in group),'empty',sum(not r['found'] for r in group),
              'false_return',sum(bool(r['found']) for r in neg),'of',len(neg))

if __name__=='__main__':
    main()
