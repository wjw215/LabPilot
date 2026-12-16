import os

import pytest

from labpilot.domain import search


@pytest.mark.skipif(not os.getenv("LAB_MODEL_CACHE"), reason="未设置本地中文模型目录")
def test_hybrid():
    rows = [
        {
            "title": "实验室合成制度",
            "text": "电子设备采购须保留发票和订单凭证。\f会议差旅住宿需要提供酒店住宿清单。",
            "version": 1,
        }
    ]
    for q, n in [("设备报销要哪些发票", 1), ("出差住宿清单", 2)]:
        hits = search(rows, q)
        assert hits and "rerank" in hits[0] and hits[0]["page"] == n, hits
        print(hits[0]["method"], hits[0]["source"], hits[0]["page"])
    rows[0].update(text="服务器充值报销凭证", version=2)
    assert search(rows, "服务器")[0]["version"] == 2
