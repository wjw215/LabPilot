"""Build a versioned, resumable Qdrant collection for every imported ShopSimulator SKU."""
import argparse
from contextlib import closing
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
import time

from ..domain import ROOT
from .shopsim import DEFAULT

CHUNK = 1024


def model_cache():
    folder = os.getenv('LAB_MODEL_CACHE') or ROOT.parent/'globex'/'.cache'/'retrieval-models'
    return str(Path(folder).resolve()) if Path(folder).is_dir() else None


@lru_cache(maxsize=4)
def _digest(path, stamp):
    with path.open('rb') as stream:
        return sha256(stream.read()).hexdigest()


def fingerprint(path):
    info = path.stat()
    return _digest(path.resolve(), (info.st_mtime_ns, info.st_size))


def settings(path, cache):
    from .products import _model_path, index_settings
    name = 'shopsim-sku-v1:' + fingerprint(path) + ':' + fingerprint(_model_path(cache))
    result = index_settings(name, cache)
    result.qdrant_collection = result.qdrant_collection.replace('globex_', 'shopsim_sku_')
    return result


def document(title, category, spec):
    return f'{title} {category.split("›")[-1]} {spec}'


def _encode(args):
    from .products import encoder
    import numpy as np
    cache, file, texts = args
    if file.exists():
        try:
            cached = np.load(file, allow_pickle=False)
            if cached.shape==(len(texts),512) and np.isfinite(cached).all():
                return file
        except (ValueError, OSError, EOFError):
            pass
    order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
    matrix = np.array(list(encoder(cache).embed([texts[i] for i in order], batch_size=32)), dtype='float32')
    if matrix.shape != (len(order), 512) or not np.isfinite(matrix).all():
        raise ValueError("无效的 SKU 向量")
    tmp = file.with_suffix('.tmp.npy')
    np.save(tmp, matrix[np.argsort(order)])
    tmp.replace(file)
    return file


def build(path, cache, workers):
    import numpy as np
    from qdrant_client import QdrantClient, models
    from ..globex.qdrant_product_index import _point_id
    from .sku_lexical import ensure_lexical
    ensure_lexical(path)
    config = settings(path, cache)
    name = config.qdrant_collection
    scratch = config.data_dir / 'sku-cache' / name
    scratch.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        rows = db.execute("""SELECT sku,pid,title,category,spec FROM variants JOIN products USING(pid)
                             ORDER BY variants.rowid""").fetchall()
    if not rows:
        raise ValueError("商品库为空")
    batches = [rows[i:i+CHUNK] for i in range(0, len(rows), CHUNK)]
    jobs = [(cache,scratch/f'{i:05}.npy',[document(*r[2:]) for r in batch]) for i,batch in enumerate(batches)]
    started = time.monotonic()
    print(name, len(rows), 'SKUs', flush=True)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for i, file in enumerate(pool.map(_encode, jobs), 1):
            print('embedded', min(i*CHUNK,len(rows)),round(time.monotonic()-started,1),flush=True)
    if name != settings(path,cache).qdrant_collection:
        raise RuntimeError('商品库已切换，请重试')
    with closing(QdrantClient(path=str(config.data_dir/'qdrant'))) as client:
        if not client.collection_exists(name):
            client.create_collection(name, vectors_config=models.VectorParams(size=512, distance=models.Distance.COSINE))
        for i,(batch,(_,file,_)) in enumerate(zip(batches,jobs),1):
            ids = [_point_id(r[0]) for r in batch]
            payloads = [dict(product_id=r[0],sku=r[0],canonical_product_id=r[1]) for r in batch]
            client.upsert(name,points=models.Batch(ids=ids,vectors=np.load(file).tolist(),payloads=payloads))
            print('indexed', min(i*CHUNK,len(rows)),round(time.monotonic()-started,1),flush=True)
        total = client.count(name,exact=True).count
        if total != len(rows):
            raise RuntimeError(f'Qdrant count {total} != {len(rows)}')
        print('verified',total,name,flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--catalog',type=Path,default=DEFAULT)
    parser.add_argument('--workers',type=int,choices=range(1,9),default=3)
    args = parser.parse_args()
    cache = model_cache()
    if not cache:
        parser.error("请将 LAB_MODEL_CACHE 指向已安装 BGE 模型的目录")
    build(args.catalog,cache,args.workers)
