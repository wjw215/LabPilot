"""Offline ShopSimulator Fine import and SKU-aware lookup. No live commerce calls."""
import argparse
from contextlib import closing
from decimal import Decimal
import gzip
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import unicodedata
from tempfile import TemporaryDirectory

from ..domain import ROOT
from ..globex.bm25 import terms

DEFAULT = ROOT / "data" / "shopsim" / "catalog.sqlite3"
SOURCE = "淘宝历史快照 · ShopSimulator Fine · 2025-06"
DIGEST = "f51c33217061479f9c95a1068621fcd38e4883ae3d2f6a1627037bea934f2125"
IDENTIFIER = re.compile(r"(?<![A-Z0-9])P\d{4,}(?:-S\d+)?(?![A-Z0-9-])", re.I)


def normalize_query(query):
    query = unicodedata.normalize("NFKC", query).lower().strip()
    query = re.sub(r"^(?:请)?(?:帮我)?(?:找一下|找一款|找个|推荐一款|搜一下|查一下)", "", query)
    return " ".join(query.split())


def build_index(rows, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as folder:
        path = Path(folder) / "catalog.sqlite3"
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE products(pid TEXT UNIQUE, title TEXT, shop TEXT, category TEXT);
                CREATE TABLE variants(pid TEXT, sku TEXT UNIQUE, spec TEXT, cents INTEGER);
                CREATE INDEX by_product ON variants(pid);
                CREATE VIRTUAL TABLE search USING fts5(title, leaf, specs);
            """)
            for row in rows:
                axes = row["customization_options"]
                if len(axes) != 1:
                    continue  # Independent axes don't identify a purchasable combination.
                pid = "P" + row["asin"]
                variants = [(pid, pid+"-S"+v["asin"], v["value"], round(v["price"]*100))
                            for v in next(iter(axes.values()))
                            if v.get("is_available") and v["price"] > 0 and v["asin"] and v["value"]]
                if not variants:
                    continue
                category = row["category"]
                key = db.execute("INSERT INTO products VALUES(?,?,?,?)",
                                 (pid, row["title"], row["shop_name"], category)).lastrowid
                db.executemany("INSERT INTO variants VALUES(?,?,?,?)", variants)
                specs = dict.fromkeys(t for _, _, value, _ in variants for t in terms(value))
                db.execute("INSERT INTO search(rowid,title,leaf,specs) VALUES(?,?,?,?)",
                           (key, " ".join(terms(row["title"])), " ".join(terms(category.split("›")[-1])),
                            " ".join(specs)))
            counts = db.execute("SELECT (SELECT count(*) FROM products),count(*) FROM variants").fetchone()
            if not counts[0]:
                raise ValueError("没有可用的单维规格")
        path.replace(target)
    return counts


def _choose(options, words, cap):
    # A named option must not be exchanged for another just to make the budget.
    tokens_by_sku = [(v, set(terms(v["spec"]))) for v in options]
    sets = [tokens for _, tokens in tokens_by_sku]
    varying = set.union(*sets) - set.intersection(*sets)
    required = {w for w in words if re.fullmatch(r"\d{4,}|单盘|双盘", w)}
    required.update(words & varying)
    matching = [(len(words & tokens), v) for v, tokens in tokens_by_sku if required <= tokens]
    if not matching:
        return None, "spec_mismatch"
    eligible = [pair for pair in matching if cap is None or pair[1]["cents"] <= cap]
    if not eligible:
        return min(matching, key=lambda pair: pair[1]["cents"])[1], "over_price_cap"
    return max(eligible, key=lambda pair: pair[0])[1], None


def exact(path, query, max_yuan, category, top_k):
    query = normalize_query(query)
    ids = list(dict.fromkeys(IDENTIFIER.findall(query.upper())))
    words = set(terms(IDENTIFIER.sub(" ", query)))
    cap = None if max_yuan is None else int(Decimal(str(max_yuan)) * 100)
    items, filtered, seen = [], [], set()
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        for pid in dict.fromkeys(x.split("-S")[0] for x in ids):
            row = db.execute("SELECT * FROM products WHERE pid=?", (pid,)).fetchone()
            if not row:
                continue
            seen.add(pid)
            leaf = row["category"].split("›")[-1]
            options = db.execute("SELECT * FROM variants WHERE pid=? ORDER BY rowid", (pid,)).fetchall()
            seen.update(v["sku"] for v in options)
            specific = [x for x in ids if x.startswith(pid+"-S")]
            if specific:
                options = [v for v in options if v["sku"] in specific]
                if not options:
                    continue
            if category and category not in row["category"].split("›"):
                variant, reason = None, "category_mismatch"
            else:
                variant, reason = _choose(options, words, cap)
            if reason:
                if len(filtered) < 5:
                    record = dict(product_id=pid, title=row["title"], category=leaf, reason=reason)
                    if variant:
                        record.update(sku_id=variant["sku"], price_major=variant["cents"]/100, currency="CNY")
                    filtered.append(record)
                continue
            items.append(dict(product=pid, product_id=pid, sku=variant["sku"], title=row["title"],
                              spec=variant["spec"], reference_cents=variant["cents"], invoice="未知",
                              method="exact_id_lookup",
                              source=SOURCE, shop=row["shop"], category=leaf))
    meta = dict(recall_strategy="exact_id_lookup", source=SOURCE, filtered_out=filtered,
                rerank_applied=False, existence_checked=True,
                missing_identifiers=[x for x in ids if x not in seen])
    return items[:top_k], meta


def main():
    parser = argparse.ArgumentParser(description="导入 ShopSimulator Fine 商品快照")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--images-only", action="store_true", help="只补充图片地址，保留原商品库与向量索引")
    args = parser.parse_args()
    if hashlib.sha256(args.archive.read_bytes()).hexdigest() != DIGEST:
        parser.error("文件与已验证的 Fine 快照不一致，请检查版本和完整性")
    if args.images_only and not DEFAULT.is_file():
        parser.error("请先导入商品库")
    from . import product_media
    with gzip.open(args.archive) as f:
        rows = json.load(f)
    if not args.images_only:
        products, variants = build_index(rows, DEFAULT)
        print(f"{SOURCE} · {products} 件商品 · {variants} 个规格 · {DEFAULT}")
    product_media.build(rows, DEFAULT)
    print("图片地址已保存", DEFAULT.with_suffix(".images.sqlite3"))


if __name__ == "__main__":
    main()
