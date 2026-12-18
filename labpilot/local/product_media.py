"""Presentation data for ShopSimulator cards, outside the hashed retrieval catalog."""
from contextlib import closing
import logging
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from .shopsim import SOURCE

log = logging.getLogger(__name__)

# Only the public Alibaba image hosts in the verified snapshot. No query strings,
# credentials, arbitrary protocols or server-side image fetching.
IMAGE = re.compile(r"https://(?:img|cbu01)\.alicdn\.com/[A-Za-z0-9_./!~,\-]+")
SKU = re.compile(r"P([0-9]+)-S([0-9]+)")


def _image(value):
    return value if isinstance(value, str) and IMAGE.fullmatch(value) and ".." not in value.split("/") else None


def build(rows, catalog):
    """Save only URLs for the exact SKUs in this catalog. No changes to its fingerprint."""
    target = catalog.with_suffix(".images.sqlite3")
    with TemporaryDirectory(dir=target.parent) as folder:
        path = Path(folder) / target.name
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE main_image(pid TEXT PRIMARY KEY, url TEXT) WITHOUT ROWID;
                CREATE TABLE sku_image(sku TEXT PRIMARY KEY, url TEXT) WITHOUT ROWID;
            """)
            with closing(sqlite3.connect(catalog.resolve().as_uri()+"?mode=ro",uri=True)) as src:
                valid = {sku for (sku,) in src.execute("SELECT sku FROM variants")}
                products = {pid for (pid,) in src.execute("SELECT pid FROM products")}
            for row in rows:
                axes = row["customization_options"]
                if len(axes) != 1:
                    continue
                pid = "P"+row["asin"]
                if pid not in products:
                    continue
                main = next((url for url in row.get("images") or [] if _image(url)),None)
                if main:
                    db.execute("INSERT INTO main_image VALUES(?,?)",(pid,main))
                for v in next(iter(axes.values())):
                    url = _image(v.get("image"))
                    sku = pid+"-S"+str(v.get("asin"))
                    if url and sku in valid:
                        db.execute("INSERT INTO sku_image VALUES(?,?)",(sku,url))
        path.replace(target)


def for_messages(catalog, messages):
    """Decorate the web response only. Never send asset URLs to the agent or reflector."""
    media = {}
    for msg in messages:
        for kind, card in msg.get("cards",[]):
            if kind not in ("products","compare","selected"):
                continue
            for item in ([card] if kind=="selected" else card.get("items",[])):
                sku = item.get("sku","")
                if item.get("source")!=SOURCE or sku in media:
                    continue
                match = SKU.fullmatch(sku)
                if not match or item.get("product_id")!="P"+match[1]:
                    continue
                media[sku] = dict(url=f"https://item.taobao.com/item.htm?id={match[1]}&skuId={match[2]}")
    path = Path(catalog).with_suffix(".images.sqlite3")
    if not media or not path.is_file():
        return media
    try:
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=.2)) as db:
            for sku, assets in media.items():
                spec, main = db.execute("""SELECT (SELECT url FROM sku_image WHERE sku=?),
                                                (SELECT url FROM main_image WHERE pid=?)""",
                                        (sku,sku.split("-S")[0])).fetchone()
                assets.update(spec=_image(spec),main=_image(main))
    except sqlite3.Error as exc:
        log.warning("商品图片索引暂不可用：%s", type(exc).__name__)
    return media
