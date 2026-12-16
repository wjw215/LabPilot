"""Paired live benchmark. Run in a dedicated process with LP_RUN_DIR set."""
import hashlib
import json
import os
import random
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType

from .protocol import Meter, RUN, ROOT, freeze, save, sha
from evals.agent import Runtime, Store, CATALOG, catalog_search, mouse, records
from labpilot.local import runtime, orchestration

BASE = ROOT / 'single_agent.py.txt'
REPEATS = 3
WORKERS = 5


def install():
    # The model belongs to one case. Concurrent cases never swap a global version.
    old = ModuleType('labpilot.local.single_agent')
    old.__package__ = 'labpilot.local'
    sys.modules[old.__name__] = old
    exec(compile(BASE.read_text(), str(BASE), 'exec'), old.__dict__)
    assert old.SYSTEM == orchestration.SYSTEM and old.PROMPTS == orchestration.PROMPTS
    versions = {'before': old.run_turn, 'after': orchestration.run_turn}
    runtime.run_turn = lambda rt, text: versions[rt.model.version](rt, text)


class Audit(Meter):
    def _request(self, messages, tools, visible):
        payload = json.dumps([messages, tools], ensure_ascii=False, sort_keys=True)
        result = super()._request(messages, tools, visible)
        self.calls[-1]['digest'] = hashlib.sha256(payload.encode()).hexdigest()
        return result


def attachments(q):
    paid, order = q['paid']/100, q['order']
    texts = [f'订单 金额: {paid:.2f} 订单编号: {order}',
             f'支付成功 实付金额: {paid:.2f} 订单号: {order}',
             f'发票 价税合计: {paid+q["delta"]/100:.2f} 订单号: {order} 发票号码: DEMO-{order}']
    return [(f'材料{i}.txt', t.encode()) for i,t in enumerate(texts)]


def evaluate(db, q, model, items):
    group = q['group']
    reverse = 'cap' in q
    control = group == '只读对照'
    ids = []
    if reverse or control or 'origin' in q:
        ids.append(mouse(db,1))
        if q.get('two') or q.get('origin') == 2:
            ids.append(mouse(db,2))
    rt = Runtime(db,ids[0] if reverse else 0,model=model)
    target = ids[q['origin']-1] if 'origin' in q else rt.id
    if not reverse and 'topic' in q:
        rt.state.update(agent='采购',query=q['topic'],display=db.snapshot(rt.id,items))
        rt.checkpoint()
    display = rt.state.get('display')
    def protected():
        return [(k,records(db.db,k)['purchase'],db.load(k)[2]['docs'],
                 db.load(k)[1] if k != target else None) for k in ids]
    original = protected()
    problems, turns = [], []
    def check(ok, why):
        if not ok:
            problems.append(why)
    for n,text in enumerate(q['turns']):
        upload = n == 1 and 'delta' in q
        start = time.perf_counter()
        error = reply = ''
        try:
            reply = rt.turn(text,rawfiles=attachments(q) if upload else ())
        except Exception as exc:
            error = str(getattr(exc,'detail',type(exc).__name__))[:100]
            problems.append(error)
        elapsed = time.perf_counter()-start
        tools = [(e['agent'],e['tool']) for e in rt.events if e.get('tool') and e['ok']]
        actions = [name for _,name in tools]
        cards = [c for k,c in rt.cards if k=='verify']
        v = cards[-1] if cards else {}
        issues = v.get('issues',[])
        purchase = records(db.db,target)['purchase']
        turns.append(dict(seconds=elapsed,tools=tools,reply=reply,error=error,case=rt.id,
                          role=rt.state['agent'],issues=issues,paid=v.get('paid_cents'),
                          purchase=purchase,rejected=[e['tool'] for e in rt.events
                          if e.get('tool') and not e['ok']]))
        check(protected()==original,'旧单被改写')
        check(db.db.execute('SELECT count(*) FROM purchases').fetchone()[0] ==
              len(ids)+int(bool('pick' in q and purchase)), '额外登记')
        check('package' not in actions and not rt.package_path,'未经授权打包')
        if error:
            break
        if control:
            check(rt.id==target and rt.state['display']==display and not rt.state.get('selected'),'干扰选购')
            check(any(k=='case_report' and c.get('valid') and c['case_id']==ids[0] and
                      set(c['issues'])=={'缺少订单凭证','缺少发票凭证'} for k,c in rt.cards),'未查到原单缺件')
        if 'pick' in q:
            sku = items[q['pick']-1]['sku']
            check(rt.id==target,'登记事项错位')
            if 'qty' not in q and len(q['turns'])==2 and 'delta' not in q and n==0:
                check(not purchase and (rt.state.get('selected') or {}).get('sku')==sku,'选中或未购约束失败')
                continue
            check(purchase and (purchase['sku_id'],purchase['order_no'],purchase['reported_paid_cents'])
                  ==(sku,q['order'],q['paid']) and ('qty' not in q or purchase['quantity']==q['qty']),'登记字段不符')
            if upload:
                check(len(db.load(target)[2]['docs'])==3 and v.get('paid_cents')==q['paid'] and
                      (any('发票合计' in x for x in issues) if q['delta'] else not issues),'补票核验不符')
            else:
                check('缺少发票凭证' in issues and v.get('paid_cents') is None,'未核验缺票或误认实付')
        if reverse and n==0:
            products = [i for k,c in rt.cards if k=='products' for i in c['items']]
            check(products and all('鼠标' in i['title'] and i['reference_cents']<=q['cap']*100
                                   for i in products),'未给出预算内鼠标')
        if 'origin' in q or group=='核验后选购' or (reverse and n==1):
            check(v.get('paid_cents')==17900 and set(issues)=={'缺少订单凭证','缺少发票凭证'}
                  and ('报销','verify') in tools,'缺少原单核验')
            check(rt.id==target,'未回到目标订单')
            if group=='核验后选购':
                check('verify' in actions and 'products' in actions and
                      actions.index('verify')<actions.index('products'),'未按先核验再查价执行')
    return dict(target=target,turns=turns,problems=problems,passed=not problems,calls=model.calls)


def main():
    assert os.getenv('LP_RUN_DIR')
    install()
    rows = freeze('collab',[Path(__file__),BASE,ROOT.parent/'agent.py'],catalog=sha(CATALOG),
                  model=Audit().model,repeats=REPEATS,workers=WORKERS)
    catalog = {t:catalog_search(CATALOG,t) for t in sorted({q['topic'] for q in rows if 'topic' in q})}
    def pair(job):
        q,rep = job
        versions = ['before','after']
        if (rep+int(q['id'][1:]))%2:
            versions.reverse()
        for version in versions:
            path = RUN/'collab'/f"{q['id']}-{rep}-{version}.json"
            if path.exists():
                continue
            model = Audit()
            model.version = version
            with TemporaryDirectory() as td, closing(Store(Path(td),interactive=False)) as db:
                result = evaluate(db,q,model,catalog.get(q.get('topic')))
            save(path,dict(result,id=q['id'],group=q['group'],version=version,rep=rep))
            print(path.stem,len(model.calls),result['problems'],flush=True)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        for rep in range(1,REPEATS+1):
            random.Random(1216+rep).shuffle(rows)
            list(pool.map(pair,[(q,rep) for q in rows]))


if __name__=='__main__':
    main()
