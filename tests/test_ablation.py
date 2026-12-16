import pytest

from evals import ablation as a


def offer(sku, model, price):
    return a.p.Candidate(dict(sku=sku, product=model, reference_cents=price),
                         "鼠标"+sku, (sku,))


def test_rankings_share_inputs(monkeypatch):
    first, second, expensive = (offer("a","X",199), offer("b","Y",200), offer("c","Z",201))
    def dense(cache, texts, eligible, query):
        assert [c for _, c in eligible] == [first, second]
        return [(1, second), (.25, first)]
    def sparse(query, items):
        assert items == [first, second]
        return [(2, first)]
    def rerank(cache, query, pool):
        assert [c for _, c in pool] == [first, second]
        return [(4, second), (3, first)]
    monkeypatch.setattr(a.p, "_dense", dense)
    monkeypatch.setattr(a.p, "bm25_rank", sparse)
    monkeypatch.setattr(a.p, "_rerank", rerank)
    count, runs = a.rankings("", [first, second, expensive], "鼠标", 2)
    assert count == 2
    assert [runs[m][0][0][1] for m in a.METHODS] == [first, second, first, second]
    monkeypatch.setattr(a.p, "_rerank", lambda *args: [(1, first)])
    with pytest.raises(ValueError, match="候选池"):
        a.rankings("", [first, second], "鼠标", 2)
    monkeypatch.setattr(a.p, "_dense", lambda *args: [])
    with pytest.raises(ValueError, match="向量召回"):
        a.rankings("", [first, second], "鼠标", 2)


def test_pool_and_top6_are_different():
    pairs = [(1, offer(str(i), str(i//2), 10)) for i in range(14)]
    result = a.evaluate(pairs, 2, ["1","6"])
    assert result["found"] == list("012345")
    assert result["pool_recall"] == 1
    assert result["recall"] == result["mrr"] == 0.5
    assert result["hit1"] == 0 and result["hit6"] == 1
    negative = a.evaluate([], 0, [])
    def row(gold, value):
        return dict(group="check", gold=gold, results=dict.fromkeys(a.METHODS,value))
    report = a.summary([row(["1","6"], result), row([], negative)])
    assert report["all"]["n"] == 1 and report["negative"]["rrf"] == 1
    assert report["all"]["rerank"]["recall"] == 0.5
