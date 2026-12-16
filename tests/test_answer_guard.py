import json
from contextlib import closing

from labpilot.local.runtime import Runtime
from labpilot.local.store import Store


def product_call():
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": "products-1",
            "type": "function",
            "function": {
                "name": "products",
                "arguments": json.dumps({"query": "收纳盒"}),
            },
        }],
    }


class MisstatingModel:
    def __init__(self):
        self.steps = iter([
            product_call(),
            {"role": "assistant", "content": "Atlas 收纳盒参考价 ¥69.90。"},
        ])
        self.repairs = 0

    def __call__(self, messages, tools):
        return next(self.steps), {"prompt_tokens": 10, "completion_tokens": 5}

    def summarize(self, messages, tools):
        self.repairs += 1
        payload = json.loads(messages[-1]["content"])
        assert payload["violations"][0]["expected_cents"] == 69900
        assert payload["authoritative_products"][0]["reference_cents"] == 69900
        return {
            "role": "assistant",
            "content": "Atlas 收纳盒参考价 ¥699.00。",
        }, {"prompt_tokens": 20, "completion_tokens": 8}


def test_harness_repairs_product_price_claim_from_tool_fact(tmp_path):
    catalog = tmp_path / "catalog.jsonl"
    catalog.write_text(json.dumps({
        "title": "Atlas 收纳盒",
        "category": "家居生活",
        "canonical_product_id": "BOX-1",
        "skus": [{
            "currency": "CNY",
            "sku_id": "BOX-1-S1",
            "spec": "标准版",
            "price_major": 699,
            "stock": 1,
        }],
    }))
    with closing(Store(tmp_path / "store")) as store:
        model = MisstatingModel()
        frames=[]
        runtime = Runtime(store, model=model, catalog=catalog,emit=lambda k,v:frames.append((k,v)))
        reply = runtime.turn("帮我找一个收纳盒")

    assert [v for k,v in frames if k=="delta"]==[reply]
    assert reply == "Atlas 收纳盒参考价 ¥699.00。"
    assert model.repairs == 1
    assert any(event.get("answer_guard") == "repaired" for event in runtime.events)

