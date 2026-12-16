from evals.benchmark import evaluate


def test_policy_retrieval_baseline(monkeypatch):
    monkeypatch.delenv("LAB_MODEL_CACHE", raising=False)
    result = evaluate()
    assert result["positive"] == 16 and result["negative"] == 4
    assert result["hit3"] == 1, [c for c in result["cases"]
                                if c["expected"] != "-" and not c["rank"]]
