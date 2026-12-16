"""Compare local policy retrieval. No reader, judge, or external API required."""
import json
import os
import re
from statistics import mean

from .bench import data, score, kb, CACHE, RUN
from evals.round2.rag import read
from evals import suites
from labpilot.domain import search as legacy_search
from labpilot.local.validity import retrieve


def evaluate(profile, docs, original, demo, *, legacy=False):
    result = {'profile': profile}
    for name, questions in [('original', original), ('round2', read('policy'))]:
        entries = []
        for q in questions:
            hits = kb.search(docs, q['query'], profile, 5)
            metrics = score(hits, q) if q['gold'] else {}
            entries.append(dict(**q, hits=hits[:3], metrics=metrics))
        result[name] = entries
    result['demo'] = []
    result['dates'] = []
    for q in suites.policy_cases():
        if q['group'] == 'validity':
            result['dates'].append(dict(**q, **suites.temporal(q)))
            continue
        if legacy:
            # At the fixed demo evaluation date all four synthetic editions are valid.
            query = q['query']
            if re.search('鼠标|电脑|硬盘|显示器|键盘', query):
                query += ' 设备采购 比价'
            hits = legacy_search(demo, query, 3)
        else:
            hits = retrieve(suites.DEMO, q['query'], q['day'])[0]['hits']
        rank = next((i for i,h in enumerate(hits,1)
                     if h['source'].startswith(q['target']+'-') and q['phrase'] in h['text']),0)
        result['demo'].append(dict(**q, hits=hits, rank=rank))
    return result


def main():
    os.environ.setdefault('LAB_MODEL_CACHE', str(CACHE))
    out = RUN.parent/'sections'
    out.mkdir(parents=True, exist_ok=True)
    docs, original = data()
    demo = [dict(title=f.name, text=f.read_text(), version=1) for f in sorted(suites.DEMO.glob('*.md'))]
    page = dict(size=360, overlap=72, boundary=True, title=False, model='bge', method='dense', link_slides=True)
    results = []
    for label, profile in [('page', page), ('heading', kb.profile())]:
        result = evaluate(profile, docs, original, demo, legacy=label=='page')
        results.append(result)
        (out/(label+'.json')).write_text(json.dumps(result, ensure_ascii=False, indent=1))
    lines = ['# 按页与按标题切块的本地检索对照', '',
             '学校两版均用 BGE。原版按页切块并对首条命中做相邻页扩展，新版按标题组织全文。'
             '示例库从原混合检索切换到相同的 BGE 配置，因此示例成绩也受检索模型变化影响。','',
             '|学校资料|题数|原 Recall@1|新 Recall@1|原 Recall@3|新 Recall@3|原 Top3 平均字符|新 Top3 平均字符|',
             '|---|---:|---:|---:|---:|---:|---:|---:|']
    for name,title in [('original','原题'),('round2','扩展题')]:
        for split in ['dev','test']:
            groups = [[e['metrics'] for e in r[name] if e['split']==split and e['metrics']] for r in results]
            values = [format(mean(m[k] for m in group),'.1f' if k=='chars3' else '.2%')
                      for k in ['recall1','recall3','chars3'] for group in groups]
            lines.append(f'|{title} {split}|{len(groups[0])}|'+ '|'.join(values)+'|')
    lines += ['', 'Recall 按题计算，取前 K 块中命中的金标证据比例，再对题目取平均。'
              '每条证据都要匹配文档、原始页码和该页内的原文短语。无答案题不计入召回率。', '']
    for label,r in zip(['原版','新版'],results):
        positive=[q for q in r['demo'] if q['target']!='-']
        negative=[q for q in r['demo'] if q['target']=='-']
        lines.append(f"- {label}示例正例命中 {sum(bool(q['rank']) for q in positive)}/{len(positive)}，"
                     f"无答案题有返回 {sum(bool(q['hits']) for q in negative)}/{len(negative)}，"
                     f"版本日期检查通过 {sum(not q['critical'] for q in r['dates'])}/{len(r['dates'])}。")
    parts=kb.parts_for(docs,kb.profile())
    lines += ['',f'学校材料共 {len(docs)} 份。原版 {len(kb.parts_for(docs,page))} 块，新版 {len(parts)} 块，'
              f'其中 {sum(len(h["pages"])>1 for h in parts)} 块跨页。示例库按标题和条款生成 {len(kb.parts_for(demo,kb.profile()))} 块。','',
              '## 复测边界','',
              '首版在扩展测试题上 Recall@3 为 82.5%。检查误召回后修正幻灯片的页尾标题识别，并恢复原版不附加文件名的配置。'
              '本次使用相同题集复测，不能用来估计新题泛化收益。学校原题和扩展题分开统计，不合并样本。'
              '本次只评估检索，未测试回答质量和拒答。','',
              '用 python -m evals.school.prepare 重建学校资料，再运行 python -m evals.school.sections。']
    (out/'report.md').write_text('\n'.join(lines)+'\n')
    print('\n'.join(lines))


if __name__=='__main__':
    main()
