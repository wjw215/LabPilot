"""Local retrieval depth sweep. Uses the default Globex pipeline and school dense profile."""
import argparse
import asyncio
import json
import math
import os
import shutil
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory
from time import perf_counter

from labpilot.local import products, school
from . import suites
from .school.bench import CACHE, contains_evidence, data

PRODUCT_N = (20, 32, 64)
PRODUCT_K = (3, 5, 6, 8)
POLICY_K = (1, 2, 3, 4, 5, 8, 12)
OUT = Path(__file__).parent / "runs" / "top-n-k"


class Probe(products.CatalogSearchUseCase):
    """Observe the real re-ranker input and output without changing candidate selection."""

    async def _rerank(self, spec, scored):
        self.pool = scored
        self.ranked = await super()._rerank(spec, scored)
        return self.ranked


async def measure(search, row, n, k):
    spec = products.ProductSearchSpec(
        normalized_query=row["query"], category=products._normalize_category(None, row["query"]),
        price_max_major=row["budget"], ship_to=row.get("ship_to"), top_k=k,
        excluded_material_tags=row.get("excluded_material_tags", ()),
        required_material_tags=row.get("required_material_tags", ()),
    )
    search.pool = search.ranked = []
    start = perf_counter()
    response = await search.execute(spec)
    ms = (perf_counter() - start) * 1000
    if response["recall_strategy"] != "embedding_rerank":
        raise RuntimeError((row["id"], response["recall_strategy"]))
    eligible = [p for _, p in search.ranked if search._reject_reason(p, spec) is None]
    if [p.product_id for p in eligible[:k]] != [x["product_id"] for x in response["hits"]]:
        raise ValueError("ranked prefix differs from Globex")
    return dict(id=row["id"], group=row["group"], gold=row["gold"], n=n, k=k,
                depth=len(search.pool), ms=ms,
                ranked=[p.canonical_product_id or p.product_id for p in eligible])


def same_pool(base, k):
    """At N=32, K<=8 starts at 32. A changed stopping threshold can change the pool."""
    if k == base["k"]:
        return True
    if k < base["k"]:
        return base["depth"] <= 32
    return len(base["ranked"]) >= k or base["depth"] >= 256


async def product_runs(cache, out):
    from labpilot.globex.qdrant_product_index import QdrantProductIndex
    from labpilot.globex.index_bootstrap import bootstrap_product_index

    repo, digest = products.load_catalog(suites.CATALOG)
    settings = products.index_settings(digest, cache)
    cases = [row for row, _ in suites.product_cases()]
    with TemporaryDirectory() as td:
        # Run against a private copy so a benchmark does not lock the app's Qdrant.
        source = settings.data_dir / "qdrant"
        settings.data_dir = Path(td)
        if source.is_dir():
            shutil.copytree(source, Path(td) / "qdrant", ignore=shutil.ignore_patterns(".lock"))
        index = QdrantProductIndex(settings)
        try:
            encoder = products.LocalEmbedding(cache)
            collection = settings.qdrant_collection
            client = index._client
            if not (await client.collection_exists(collection) and
                    (await client.count(collection, exact=True)).count == len(await repo.list_all())):
                if not await bootstrap_product_index(repo, encoder, index):
                    raise RuntimeError("product index unavailable")
            searches = {n: Probe(repo, encoder, index, products.LocalReranker(cache),
                                 recall_candidates=n) for n in PRODUCT_N}
            await measure(searches[32], cases[0], 32, 5)
            with (out / "product.jsonl").open("w") as f:
                for i, row in enumerate(cases):
                    # Rotate run order to spread warm-up and thermal effects.
                    offset = i % len(PRODUCT_N)
                    for n in PRODUCT_N[offset:] + PRODUCT_N[:offset]:
                        base = await measure(searches[n], row, n, 5)
                        print(json.dumps(base), file=f, flush=True)
                        if n == 32:
                            for k in PRODUCT_K:
                                if not same_pool(base, k):
                                    extra = await measure(searches[n], row, n, k)
                                    print(json.dumps(extra), file=f, flush=True)
                    if i % 10 == 0 or i == len(cases)-1:
                        print("products", i+1, "/", len(cases), flush=True)
        finally:
            await index.close()


def evidence(hit, gold):
    return [j for j, (doc, page, phrase) in enumerate(gold)
            if hit["source"] == doc and contains_evidence(hit, page, phrase)]


def policy_runs(out):
    from .round2.rag import read

    docs, _ = data()
    config = school.profile()
    if config["method"] != "dense" or config.get("link_slides"):
        raise ValueError("This experiment requires the dense school profile without slide expansion")
    questions = read("policy")
    school.search(docs, questions[0]["query"], config, limit=max(POLICY_K))
    with (out / "policy.jsonl").open("w") as f:
        for row in questions:
            start = perf_counter()
            hits = school.search(docs, row["query"], config, limit=max(POLICY_K))
            ms = (perf_counter() - start) * 1000
            ranked = [dict(source=h["source"], page=h["page"], offset=h["offset"],
                           chars=len(h["text"]), evidence=evidence(h, row["gold"])) for h in hits]
            result = dict(id=row["id"], split=row["split"], gold=len(row["gold"]), ranked=ranked, ms=ms)
            print(json.dumps(result, ensure_ascii=False), file=f)


def product_score(row, k):
    # Cut actual cards first. Multiple platforms can occupy different slots for the same model.
    return suites.scores(row["ranked"][:k], row["gold"], k)


def policy_score(row, k):
    hits = row["ranked"][:k]
    covered = {j for h in hits for j in h["evidence"]}
    return dict(recall=len(covered) / row["gold"],
                precision=sum(bool(h["evidence"]) for h in hits) / max(1, len(hits)),
                chars=sum(h["chars"] for h in hits))


def latency(rows):
    values = sorted(r["ms"] for r in rows)
    return dict(p50_ms=median(values), p95_ms=values[math.ceil(.95 * len(values)) - 1])


def aggregate(rows, k, score):
    positives = [r for r in rows if r["gold"]]
    scores = [score(r, k) for r in positives]
    return dict(positive=len(positives), negative=len(rows)-len(positives),
                empty_negative=sum(not r["ranked"] for r in rows if not r["gold"]),
                **{key: mean(s[key] for s in scores) for key in scores[0]})


def policy_summary(rows):
    results = {}
    for split in ("dev", "test"):
        group = [r for r in rows if r["split"] == split]
        results[split] = dict(latency=latency(group),
                              by_k={k: aggregate(group, k, policy_score) for k in POLICY_K})
    return results


def product_summary(rows):
    by_key = {(r["id"], r["n"], r["k"]): r for r in rows}
    if len(by_key) != len(rows):
        raise ValueError("duplicate product measurements")
    ids = [row["id"] for row, _ in suites.product_cases()]
    by_n, by_k = {}, {}
    for n in PRODUCT_N:
        group = [by_key[id_, n, 5] for id_ in ids]
        by_n[n] = dict(**aggregate(group, 5, product_score), **latency(group),
                       expanded=sum(r["depth"] > n for r in group),
                       depth=mean(r["depth"] for r in group),
                       pool_recall=mean(product_score(r, r["depth"])["recall"]
                                        for r in group if r["gold"]))
    for k in PRODUCT_K:
        group = []
        for id_ in ids:
            base = by_key[id_, 32, 5]
            group.append(base if same_pool(base, k) else by_key[id_, 32, k])
        by_k[k] = dict(**aggregate(group, k, product_score),
                       depth=mean(r["depth"] for r in group),
                       cards=mean(len(r["ranked"][:k]) for r in group),
                       changed=sum(r["depth"] != by_key[r["id"], 32, 5]["depth"] for r in group))
    return dict(by_n=by_n, by_k=by_k)


def replay_sku(path):
    """Hold archived scores and tie order fixed. No inference or latency estimates."""
    archive = json.loads(path.read_text())
    if archive["config"]["branch_limit"] != 32:
        raise ValueError("SKU replay requires 32 candidates per branch")
    rows = [r for r in archive["rows"] if r["gold"]]
    grid = []
    for n, k in [(8, 6), (16, 6), (24, 6), (32, 6), (32, 3), (32, 5), (32, 7), (32, 8)]:
        results = []
        for row in rows:
            runs = row["results"]
            pool = {sku for name in ("bm25", "embedding")
                    for sku, _, _ in runs[name]["candidates"][:n]}
            ranked = [(sku, model) for sku, model, _ in runs["rerank"]["candidates"] if sku in pool]
            if {sku for sku, _ in ranked} != pool:
                raise ValueError(f'Missing archived SKU scores for {row["id"]}')
            models = list(dict.fromkeys(model for _, model in ranked))
            if (n, k) == (32, 6) and models[:k] != runs["rerank"]["found"]:
                raise ValueError("Archived Top-6 mismatch")
            results.append(dict(depth=len(pool), **suites.scores(models, row["gold"], k)))
        grid.append(dict(n=n, k=k, count=len(rows),
                         **{m: mean(r[m] for r in results) for m in ("depth", "recall", "precision")}))
    return grid


def report(product, policy, sku=None):
    lines = [
        "# LabPilot 商品与制度检索深度实验", "",
        "## 商品 · 固定 K=5，改变起始候选数 N", "",
        "当前 Globex 默认向量召回与精排。起始候选数为 max(配置值, 4K)，同样的 K=5 下配置 8、16 和 20 "
        "都会从 20 开始。若满足约束的数量不足，候选数会翻倍，最多 256。池内召回按精排输入中满足约束的型号统计。", "",
        "|起始 N|平均精排数|扩召题数|池内召回|Recall@5|Precision@5|P50 毫秒|P95 毫秒|",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for n, v in product["by_n"].items():
        lines.append(f'|{n}|{v["depth"]:.1f}|{v["expanded"]}|{v["pool_recall"]:.2%}|'
                     f'{v["recall"]:.2%}|{v["precision"]:.2%}|{v["p50_ms"]:.0f}|{v["p95_ms"]:.0f}|')
    base = product["by_n"][32]
    lines += [
        "", "## 商品 · 固定起始 N=32，改变返回数 K", "",
        "|K|平均返回卡数|平均精排数|与 K=5 精排数不同的题数|Recall@K|Precision@K|MRR@K|负例返回空|",
        "|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for k, v in product["by_k"].items():
        lines.append(f'|{k}|{v["cards"]:.1f}|{v["depth"]:.1f}|{v["changed"]}|'
                     f'{v["recall"]:.2%}|{v["precision"]:.2%}|{v["mrr"]:.4f}|'
                     f'{v["empty_negative"]}/{v["negative"]}|')
    lines += [
        "", f'商品回归集共 {base["positive"]} 条正例和 {base["negative"]} 条空标注样本。'
        "沿用原评测，先取实际卡片前 K，再按型号去重，按正例宏平均。Precision 分母为去重后的实际型号数。"
        "空标注沿用旧目录判定，单列观察。扩召、深度、耗时与卡数覆盖全部查询。", "",
        "固定 K=5 时轮换 N 的执行顺序。P50 为中位数，P95 取升序第 ceil(0.95×题数) 项。"
        "计时覆盖预热后的单次 Globex 检索，包括查询编码、向量检索、精排、约束过滤和组卡，"
        "不含模型加载、索引打开和 Agent 调用。K 对照复用相同候选池的排序，可能改变扩召停止点时单独重跑，故不比较 K 的延迟。", "",
        "## 制度 · 固定 BGE 向量排序，改变返回块数 K", "",
        "使用学校资料及扩展题，当前按标题分块。向量排序保留前 12 块，直接截取前 K 块，无二次精排。"
        "只要 N≥K，扩大同一排序的截取范围不会改变前 K 块。", "",
        "|K|开发集召回|开发集平均字符|测试集召回|测试集命中块占比|测试集平均字符|",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    dev, test = policy["dev"], policy["test"]
    for k, v in test["by_k"].items():
        d = dev["by_k"][k]
        lines.append(f'|{k}|{d["recall"]:.2%}|{d["chars"]:.1f}|{v["recall"]:.2%}|'
                     f'{v["precision"]:.2%}|{v["chars"]:.1f}|')
    for label, split in (("开发集", dev), ("测试集", test)):
        stats, t = split["by_k"][3], split["latency"]
        lines += ["", f'{label}含 {stats["positive"]} 道正例和 {stats["negative"]} 道无答案题。'
                  f'无答案题返回空 {stats["empty_negative"]}/{stats["negative"]}。'
                  f'共享前 12 块检索 P50/P95 为 {t["p50_ms"]:.1f}/{t["p95_ms"]:.1f} 毫秒。']
    lines += [
        "", "证据须同时匹配文档、对应页和页内短语。召回按题计算证据覆盖率，命中块占比按题计算含任意金标证据的块占比。"
        "正文字符数不含出处或提示词。以上指标仅统计正例。延迟覆盖各组全部题目的预热后检索，不含文件加载。", "",
        "已有题集用于参数敏感性分析，不能据此宣称最优配置或新题泛化收益。本实验未调用生成模型，"
        "未测回答正确率、拒答率、端到端耗时或实际 Token 用量。",
    ]
    if sku:
        lines += ["", "## 附录 · SKU 双路召回离线回放", "",
                  f'使用四组排序实验的 {sku[0]["count"]} 条正例。每路分别截取前 N 个 SKU，取并集，'
                  "沿用原精排分数和同分顺序，按型号去重后取前 K。固定分数的回放不包含重新组批推理可能带来的变化，"
                  "不估算耗时。这里的目录过滤、样本和评价单位与上述 Globex 默认链路不同。", "",
                  "|每路 N|K|平均候选 SKU 数|Recall@K|Precision@K|",
                  "|---:|---:|---:|---:|---:|"]
        for v in sku:
            lines.append(f'|{v["n"]}|{v["k"]}|{v["depth"]:.1f}|{v["recall"]:.2%}|{v["precision"]:.2%}|')
    return "\n".join(lines) + "\n"


def summarize(out, sku_archive=None):
    from .round2.rag import read

    def load(name):
        return [json.loads(line) for line in (out / f"{name}.jsonl").read_text().splitlines()]

    product = product_summary(load("product"))
    rows = load("policy")
    if [(r["id"], r["split"], r["gold"]) for r in rows] != [
        (r["id"], r["split"], len(r["gold"])) for r in read("policy")
    ]:
        raise ValueError("Policy measurements incomplete or dataset changed")
    policy = policy_summary(rows)
    summary = dict(product=product, policy=policy)
    if sku_archive is not None:
        summary["sku"] = replay_sku(sku_archive)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    (out / "report.md").write_text(report(**summary))
    print(out / "report.md")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--sku-archive", type=Path, help="Optional four-way SKU ranking JSON to replay")
    parser.add_argument("--report-only", action="store_true", help="Rebuild report from both JSONL files")
    args = parser.parse_args()
    if not args.report_only:
        cache = os.environ.setdefault("LAB_MODEL_CACHE", str(CACHE))
        args.out.mkdir(parents=True, exist_ok=True)
        policy_runs(args.out)
        asyncio.run(product_runs(cache, args.out))
    summarize(args.out, args.sku_archive)


if __name__ == "__main__":
    main()
