"""FTS5 postings per SKU. The source database remains the authority for price and identity."""
from contextlib import closing
from functools import lru_cache
import sqlite3
from tempfile import TemporaryDirectory
from pathlib import Path

from ..globex.bm25 import terms
from .sku_index import fingerprint


@lru_cache(maxsize=4096)
def _tokens(text):
    return " ".join(terms(text))


def ensure_lexical(path):
    digest = fingerprint(path)
    target = path.with_name(f"sku-bm25-v1-{digest}.sqlite3")
    if target.exists():
        return target
    with TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp)/'bm25.sqlite3'
        with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as src, \
                closing(sqlite3.connect(candidate)) as db, db:
            db.execute("CREATE VIRTUAL TABLE postings USING fts5(title,leaf,spec,content='')")
            rows = src.execute("""SELECT v.rowid,title,category,spec FROM variants v
                                  JOIN products USING(pid) ORDER BY v.rowid""")
            db.executemany("INSERT INTO postings(rowid,title,leaf,spec) VALUES (?,?,?,?)",
                           ((i, _tokens(t), _tokens(c.split('›')[-1]), _tokens(s)) for i,t,c,s in rows))
            db.execute("INSERT INTO postings(postings) VALUES('optimize')")
        if fingerprint(path) != digest:
            raise RuntimeError('商品快照已更换，请重新建库')
        candidate.replace(target)
    return target


def lexical(path, words, limit):
    if not words:
        return []
    with closing(sqlite3.connect(ensure_lexical(path).resolve().as_uri()+'?mode=ro', uri=True)) as db:
        expr = ' OR '.join('"'+term+'"' for term in sorted(words))
        return db.execute("""SELECT rowid,-rank FROM postings WHERE postings MATCH ?
                             AND rank MATCH 'bm25(3,5,2)' ORDER BY rank LIMIT ?""", (expr, limit)).fetchall()
