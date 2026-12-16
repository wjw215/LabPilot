"""Frozen fixtures can be checked without contacting a model or reading local cases."""
from pathlib import Path
import hashlib
import json
from collections import Counter
import pytest
from evals.round2.rag import read, ROOT, DATA
from evals.round2.report import changed_inputs
from evals.school.bench import data

def test_frozen_inputs():
    for file in DATA.glob('*.jsonl'):
        rows=read(file.stem)
        assert len({x['id'] for x in rows})==len(rows)
        lock=json.loads((ROOT/'results'/(file.stem+'.lock.json')).read_text())
        key='evals/round2/datasets/'+file.name
        assert hashlib.sha256(file.read_bytes()).hexdigest()==lock['digests'][key]
        assert Counter(x['split'] for x in rows)==lock['counts']
        assert not {x['group'] for x in rows if x['split']=='dev'}&{x['group'] for x in rows if x['split']=='test'}

def test_evidence_matches_school_sources():
    from labpilot.local.school import CAMPUS
    if not (CAMPUS / "sources.json").is_file():
        pytest.skip("证据页核查需要本机学校资料")
    docs,old=data()
    pages={x['title']:x['text'].split('\f') for x in docs}
    cases=read('policy')
    assert all(e in pages[n][p-1] for x in cases for n,p,e in x['gold'])
    used={(n,p) for x in old for n,p,e in x['gold']}
    assert not used&{(n,p) for x in cases if x['split']=='test' for n,p,e in x['gold']}


def test_evidence_split():
    cases=read('policy')
    assert len({x['query'] for x in cases})==len(cases)
    for g in {x['group'] for x in cases if x['gold']}:
        pair=[x for x in cases if x['group']==g]
        assert {x['kind'] for x in pair}=={'direct','scenario'}
        assert pair[0]['gold']==pair[1]['gold']

def test_product_dataset_keeps_only_globex_cases():
    rows=read('product')
    assert len(rows)==83
    assert all(x['kind']=='regression' for x in rows)
    assert not any(x['id'].startswith('P') for x in rows)

def test_live_inputs_and_controls():
    rows=read('agent')
    assert all(len(x['turns'])==2 for x in rows)
    assert len({tuple(x['turns']) for x in rows})==len(rows)
    for x in rows:
        if 'uploads' in x:
            assert set(x['uploads'])=={'0','1'} and len(x['checks'])==2
    receipts=read('receipt')
    assert all(isinstance(x['paid_cents'],(int,type(None))) for x in receipts)
    for g in {x['group'] for x in receipts if x['split']=='test'}:
        assert {bool(x['issues']) for x in receipts if x['group']==g}=={True,False}


def test_historical_report_marks_code_changes_but_rejects_dataset_changes(tmp_path):
    code=tmp_path/'runner.py'
    dataset=tmp_path/'datasets'/'cases.jsonl'
    dataset.parent.mkdir()
    code.write_text('new code')
    dataset.write_text('{}\n')
    lock={'digests':{
        str(code):'old-code',
        str(dataset):hashlib.sha256(dataset.read_bytes()).hexdigest(),
    }}

    changed=changed_inputs(lock,project=Path('/'))

    assert changed==[str(code)]
    dataset.write_text('{"changed":true}\n')
    with pytest.raises(ValueError,match='Dataset changed'):
        changed_inputs(lock,project=Path('/'))
