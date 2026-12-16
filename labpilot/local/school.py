"""Public school documents. Physical PDF pages and original offsets remain stable."""
import json
import os
from functools import lru_cache
from pathlib import Path
from .store import read_granted
from .sections import chunk_sections
from .tracing import span
from ..domain import ROOT

CAMPUS = ROOT/"data"/"ecnu"/"policies"
DEFAULT = dict(size=360,overlap=60,boundary=False,title=False,model="bge",method="rerank")


def profile():
    path=CAMPUS/"profile.json"
    if path.is_file():
        return json.loads(read_granted(path))
    return dict(DEFAULT,chunking="heading",overlap=72,boundary=True,title=False,method="dense")


def parts_for(rows,config):
    args = config["size"],config["overlap"],config["boundary"]
    if config.get("chunking")=="heading":
        return list(chunk_sections(rows,windows,*args,pack_paragraphs=config.get("pack_paragraphs",True)))
    return list(chunks(rows,*args))


def default_folder(demo):
    return CAMPUS if (CAMPUS/"sources.json").is_file() else demo


def manifest(folder):
    return json.loads(read_granted(folder/"sources.json")) if folder.resolve()==CAMPUS.resolve() else {}


def windows(text,size,overlap,boundary):
    if not 0 <= overlap < size <= 440:
        raise ValueError("bad window")
    start=0
    while start<len(text):
        stop=min(len(text),start+size)
        if boundary and stop<len(text):
            floor=start+max(size//2,overlap+1)
            split=max(text.rfind(sep,floor,stop) for sep in ('。','\n','；','！','？'))
            if split>=floor:
                stop=split+1
        yield start,text[start:stop]
        if stop==len(text):
            break
        start=stop-overlap


def chunks(rows,size,overlap,boundary):
    for row in rows:
        for page,body in enumerate(row["text"].split("\f"),1):
            for offset,part in windows(body,size,overlap,boundary):
                if part.strip():
                    yield dict(source=row["title"],version=row["version"],page=page,offset=offset,text=part)


@lru_cache(maxsize=1)
def mini_model():
    import onnxruntime as ort
    from tokenizers import Tokenizer
    folder=CAMPUS.parent/"minilm"
    tokenizer=Tokenizer.from_file(str(folder/"tokenizer.json"))
    tokenizer.enable_padding(pad_id=1,pad_token="<pad>")
    tokenizer.enable_truncation(max_length=512)
    opt=ort.SessionOptions()
    opt.intra_op_num_threads=2
    return tokenizer,ort.InferenceSession(str(folder/"model_quantized.onnx"),opt,providers=["CPUExecutionProvider"])


def embed(texts,model,*,queries=False):
    import numpy as np
    if model=="bge":
        from .products import encoder
        enc=encoder(os.environ["LAB_MODEL_CACHE"])
        matrix=np.stack(list(enc.query_embed(list(texts)) if queries else enc.embed(list(texts))))
    elif model=="mini":
        tokenizer,session=mini_model()
        batches=[]
        for i in range(0,len(texts),8):
            batch=tokenizer.encode_batch(list(texts[i:i+8]))
            feed={key:np.array([getattr(x,attr) for x in batch],dtype=np.int64)
                  for key,attr in (("input_ids","ids"),("attention_mask","attention_mask"),("token_type_ids","type_ids"))}
            out=session.run(None,feed)[0]
            mask=feed["attention_mask"][:,:,None]
            batches.append((out*mask).sum(1)/mask.sum(1))
        matrix=np.vstack(batches)
    else:
        raise ValueError("unknown embedding")
    norms=np.linalg.norm(matrix,axis=1,keepdims=True)
    if (norms<=0).any() or not np.isfinite(matrix).all():
        raise ValueError("invalid vector")
    return matrix/norms


@lru_cache(maxsize=3)
def matrix(texts,model,cache):
    return embed(texts,model)


def embedding_texts(parts,title):
    def render(h):
        prefix = [Path(h['source']).stem] if title else []
        if h.get("heading") and h["heading"] not in h["text"]:
            prefix.append(h["heading"])
        return "\n".join([*prefix,h["text"]])
    return tuple(map(render,parts))


def sparse(parts,query):
    from ..domain import bm25_hits, tokens
    from collections import Counter
    indexed=[(dict(title=h['source'],version=h['version']),h['page'],h['offset'],h['text'],Counter(tokens(h['text']))) for h in parts]
    raw=bm25_hits(indexed,query)
    return sorted((i for i,h in enumerate(raw) if h["score"]>0),key=lambda i:-raw[i]["score"])[:12]


def fuse(a,b):
    scores={}
    for rank in (a,b):
        for pos,i in enumerate(rank,1):
            scores[i]=scores.get(i,0)+1/(60+pos)
    return sorted(scores,key=scores.get,reverse=True)


@span("school.rerank","retriever")
def rerank(parts,query,ids):
    from ..retrieval import cross_encoder
    if not ids: return []
    ranker=cross_encoder(Path(os.environ["LAB_MODEL_CACHE"]))
    scores=ranker.score(query,[parts[i]["text"] for i in ids[:8]])
    return [i for _,i in sorted(zip(scores,ids[:8]),key=lambda x:-x[0])]


def expand_slides(parts,order):
    """Keep adjacent continuation slides with the same heading and separate page references."""
    if not order:
        return order
    lead=parts[order[0]]
    heading,sep,_=lead["text"].partition("•")
    if not sep or not 4<=len(heading)<=36 or lead["offset"] or len(lead["text"])>220:
        return order
    linked=[i for i,part in enumerate(parts)
            if part["source"]==lead["source"] and abs(part["page"]-lead["page"])==1
            and part["offset"]==0 and part["text"].startswith(heading+"•")
            and len(part["text"])+len(lead["text"])<=360]
    return [order[0],*linked,*(i for i in order[1:] if i not in linked)]


def search(rows,query,config,limit=3):
    parts=parts_for(rows,config)
    if not parts: return []
    method=config["method"]
    if method not in ("dense","bm25","rrf","rerank"):
        raise ValueError("检索策略无效")
    if method!="dense":
        with span("school.bm25","retriever"):
            lexical=sparse(parts,query)
        order=lexical
    cache=os.getenv("LAB_MODEL_CACHE")
    if method!="bm25" and not cache:
        raise ValueError("缺少 LAB_MODEL_CACHE，请配置本地检索模型")
    if method!="bm25":
        with span("school.embedding","retriever"):
            texts=embedding_texts(parts,config["title"])
            vectors=matrix(texts,config["model"],cache)
            values=vectors@embed([query],config["model"],queries=True)[0]
            dense=sorted(range(len(parts)),key=lambda i:-values[i])[:12]
        order=dense if method=="dense" else fuse(lexical,dense)
        if method=="rerank":
            order=rerank(parts,query,order)
    if config.get("link_slides"):
        order=expand_slides(parts,order)
    return [dict(parts[i],method=method,embedding=config["model"] if method!="bm25" else None)
            for i in order[:limit]]
