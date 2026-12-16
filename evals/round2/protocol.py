"""Lock each suite before inference. Separate replay output via LP_RUN_DIR."""
import os,json,datetime
from collections import Counter
from pathlib import Path
from .rag import ROOT,DATA,sha,save,read,DeepSeek
from evals.school.bench import CACHE
PROJECT=ROOT.parents[1]
RUN=Path(os.getenv('LP_RUN_DIR',ROOT/'results')).resolve()
os.environ.setdefault('LAB_MODEL_CACHE',str(CACHE))
os.environ['LAB_OTLP']='0'
os.environ.pop('LAB_TRACE_DIR',None)
class Meter(DeepSeek):
    def __init__(self):
        super().__init__()
        self.calls=[]
    def _request(self,*args,**kw):
        msg,usage=super()._request(*args,**kw)
        self.calls.append({k:usage.get(k) for k in ('prompt_tokens','completion_tokens','prompt_cache_hit_tokens')})
        return msg,usage

def freeze(name,scripts,extra=(),**options):
    data=read(name)
    assert data and len({x['id'] for x in data})==len(data)
    groups={s:{x['group'] for x in data if x['split']==s} for s in ('test','dev')}
    assert not groups['test']&groups['dev']
    assert all(x['split'] in groups for x in data)
    files=[DATA/(name+'.jsonl'),Path(__file__),ROOT/'rag.py',*scripts,*extra,*sorted((PROJECT/'labpilot').rglob('*.py'))]
    content=dict(options=options,counts=dict(Counter(x['split'] for x in data)),groups={k:len(v) for k,v in groups.items()},
                 digests={str(p.resolve().relative_to(PROJECT)):sha(p) for p in files if p.is_file()})
    lock=RUN/(name+'.lock.json')
    if lock.exists():
        saved=json.loads(lock.read_text())
        del saved['at']
        if saved!=content:raise RuntimeError("Frozen suite changed. Use a fresh LP_RUN_DIR")
    else:save(lock,dict(content,at=datetime.datetime.now(datetime.timezone.utc).isoformat()))
    (RUN/name).mkdir(parents=True,exist_ok=True)
    return data
