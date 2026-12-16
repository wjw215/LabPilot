import pytest

from evals import top_n_k as sweep


def test_card_cutoff_precedes_model_deduplication():
    row = dict(ranked=["A", "A", "B"], gold=["B"])
    assert sweep.product_score(row, 2)["recall"] == 0
    assert sweep.product_score(row, 3)["precision"] == 0.5


def test_different_k_can_require_new_adaptive_recall():
    row = dict(k=5, depth=32, ranked=list("ABCDE"))
    assert sweep.same_pool(row, 3)
    assert not sweep.same_pool(row, 6)
    assert not sweep.same_pool(dict(row, depth=64), 3)
    assert sweep.same_pool(dict(row, depth=64, ranked=list("ABCDEF")), 6)
    assert sweep.same_pool(dict(row, depth=256), 8)


def test_expansion_and_empty_labels(monkeypatch):
    monkeypatch.setattr(sweep.suites, "product_cases",
                        lambda: [(dict(id="pos"), None), (dict(id="neg"), None)])
    rows = []
    for n in sweep.PRODUCT_N:
        rows += [dict(id="pos", n=n, k=5, depth=n, ms=10, ranked=list("ABCDE"), gold=["F"]),
                 dict(id="neg", n=n, k=5, depth=256, ms=20, ranked=[], gold=[])]
    rows.append(dict(id="neg", n=32, k=3, depth=256, ms=20, ranked=[], gold=[]))
    rows.extend(dict(id="pos", n=32, k=k, depth=64, ms=12, ranked=list("ABCDEFGH"), gold=["F"])
                for k in (6, 8))
    result = sweep.product_summary(rows)
    assert result["by_n"][32]["expanded"] == 1
    assert result["by_n"][32]["p95_ms"] == 20
    assert result["by_k"][5]["recall"] == 0
    assert result["by_k"][6]["recall"] == 1
    assert result["by_k"][6]["empty_negative"] == 1
    assert result["by_k"][6]["changed"] == 1
    with pytest.raises((ValueError, KeyError)):
        sweep.product_summary(rows[:-1])


def test_policy_evidence_requires_page_and_counts_each_fact_once():
    hit = dict(source="a", text="abcdef", spans=[dict(page=1, start=0, end=3),
                                                dict(page=2, start=3, end=6)])
    labels = [("a", 2, "ef"), ("a", 1, "ef"), ("b", 2, "ef")]
    assert sweep.evidence(hit, labels) == [0]
    row = dict(gold=2, ranked=[dict(chars=6, evidence=[0]), dict(chars=2, evidence=[0]),
                               dict(chars=4, evidence=[1])])
    assert sweep.policy_score(row, 2) == dict(recall=.5, precision=1, chars=8)
    assert sweep.policy_score(row, 3)["recall"] == 1


def test_sku_replay_filters_by_sku_before_model_dedup(tmp_path):
    import json

    path = tmp_path / "archive.json"
    candidates = [[str(i), "A", i] for i in range(8)] + [["8", "B", 8]]
    runs = {"bm25": dict(candidates=candidates), "embedding": dict(candidates=candidates),
            "rerank": dict(candidates=candidates[::-1], found=["B", "A"])}
    path.write_text(json.dumps(dict(config=dict(branch_limit=32),
                                    rows=[dict(id="q", gold=["B"], results=runs)])))
    rows = sweep.replay_sku(path)
    assert rows[0]["depth"] == 8
    assert rows[0]["recall"] == 0
    assert rows[1]["depth"] == 9
    assert rows[1]["recall"] == 1
