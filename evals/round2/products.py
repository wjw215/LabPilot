"""Run the original Globex product cases without adding synthetic queries."""
from .protocol import *
from .rag import write
from evals import ablation as ab, suites


def build():
    return [dict(row,split='dev',kind='regression') for row,_ in ab.product_cases()]


def main():
    data=build()
    assert len(data)==83 and all(x['kind']=='regression' for x in data)
    if not (DATA/'product.jsonl').exists():write('product',data)
    assert read('product')==data
    rows=freeze('product',[Path(__file__),ROOT.parent/'ablation.py',ROOT.parent/'suites.py',ROOT.parent/'metrics.py'],catalog=sha(suites.CATALOG),k=ab.p.LIMIT)
    offers=ab.p.load_catalog(suites.CATALOG)
    for row in rows:
        path=RUN/'product'/(row['id']+'.json')
        if path.exists():continue
        result={}
        if row.get('skip'):result['skip']=row['skip']
        else:
            _,rank=ab.rankings(Path(os.environ['LAB_MODEL_CACHE']),offers,row['query'],row['budget'])
            result['results']={method:ab.evaluate(*rank[method],row['gold']) for method in ab.METHODS}
        save(path,result)
        print(row['id'],flush=True)
if __name__=='__main__':main()
