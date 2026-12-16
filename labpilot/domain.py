"""所有金额以分计。规则只形成经办提示，不替代财务审批。"""

import hashlib
import io
import math
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException
from PIL import Image
from pypdf import PdfReader
from .invoice_layout import page_text

ROOT = Path(__file__).resolve().parents[1]
TYPES = ("发票", "订单", "支付")
LIMIT = 8 * 1024**2


def require(test, msg, code=422):
    if not test:
        raise HTTPException(code, msg)


def extract(filename, raw):
    ext = Path(filename).suffix.lower()
    require(0 < len(raw) <= LIMIT, "文件为空或超过 8 MB")
    require(
        ext in {".pdf", ".txt", ".md", ".png", ".jpg", ".jpeg"},
        "仅支持 PDF、PNG、JPEG、UTF-8 文本或 Markdown",
    )
    pages = [""]
    try:
        if ext in (".txt", ".md"):
            return raw.decode("utf-8-sig")[:80000].split("\f"), "文本"
        if ext == ".pdf":
            require(raw.startswith(b"%PDF-"), "PDF 格式无效")
            pdf = PdfReader(io.BytesIO(raw))
            require(
                not pdf.is_encrypted and 0 < len(pdf.pages) <= 20,
                "仅支持未加密的 1 至 20 页 PDF",
            )
            pages = [page_text(p) for p in pdf.pages]
            if all(len(p.strip()) > 15 for p in pages):
                return pages, "PDF 文本"
        else:
            im = Image.open(io.BytesIO(raw))
            require(
                im.format == ("PNG" if ext == ".png" else "JPEG")
                and im.width * im.height <= 20000000,
                "图片类型错误或像素过大",
            )
            im.verify()
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - 不向用户暴露解析库内部错误
        raise HTTPException(422, "无法解析文件，请检查格式或改用文本")
    ocr = ROOT / ".build/ocr"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / ("input" + ext)
        path.write_bytes(raw)
        command = [str(ocr), str(path)] if ocr.is_file() else None
        if not command and ext != ".pdf" and shutil.which("tesseract"):
            command = ["tesseract", str(path), "stdout", "-l", "chi_sim+eng"]
        if command:
            try:
                res = subprocess.run(
                    command, check=False, capture_output=True, timeout=35, cwd=folder
                )
                if res.returncode == 0 and res.stdout.strip():
                    recognized = res.stdout.decode()[:240000].split("\f")
                    if len(recognized) == len(pages):
                        return recognized, "本地 OCR"
            except (OSError, subprocess.TimeoutExpired, UnicodeError):
                pass
    return pages, "部分文字待补录" if any(pages) else "待手填"


def fields(name, text):
    text = text.replace("：", ":").replace("￥", "¥")

    def get(pattern):
        match = re.search(pattern, text, re.IGNORECASE)
        return match[1].strip()[:90] if match else ""

    kind = next((k for k in TYPES if k in name), None)
    if not kind:
        kind = (
            "发票"
            if "发票" in text
            else "支付"
            if re.search("支付成功|付款成功|支付凭证", text)
            else "订单"
            if "订单" in text
            else "未分类"
        )
    # 有多个价格时，发票优先价税合计，订单优先实付；模糊的多金额需要人工核对。
    suffix = r"\s*:?\s*¥?\s*([0-9][\d,]*(?:\.\d{1,2})?)(?![\d.])"
    preferred = (
        r"价税合计(?:\s*[（(]小写[）)])?" if kind == "发票" else r"(?:实付(?:金额)?|支付金额)"
    )
    amounts = set(re.findall(preferred + suffix, text))
    if kind=="发票" and not amounts:
        # 扫描件常把大写金额与小写金额排在同一栏，小写字段必须与合计相邻。
        amounts=set(re.findall(r"价\s*税\s*合\s*计[^0-9¥]{0,80}?[（(]\s*小\s*写\s*[）)][零壹贰叁肆伍陆柒捌玖拾佰仟万亿圆元角分整正人民币\s]{0,60}"+suffix,text))
    if not amounts:
        amounts = set(re.findall(r"(?:合计金额|金额|总价|¥)" + suffix, text))
    amount = next(iter(amounts)) if len(amounts) == 1 else ""
    cents = (
        int(Decimal(amount.replace(",", "")) * 100)
        if re.fullmatch(r"\d{1,9}(?:\.\d\d?)?", amount.replace(",", ""))
        else None
    )
    return {
        "kind": kind,
        "cents": cents,
        "merchant": get(r"(?:商家|商户|收款方|销售方|店铺)(?:名称)?[^\S\r\n]*:[^\S\r\n]*([^\r\n]+)"),
        "ref": get(r"(?:商户订单号|订单编号|交易订单号|订单号)[^\S\r\n]*:?[^\S\r\n]*([\w-]+)"),
        "number": get(r"发\s*票\s*号(?:\s*码)?[^\S\r\n]*:?[^\S\r\n]*([A-Za-z0-9][A-Za-z0-9_-]*)(?!\w)"),
    }


def review(request, docs):
    """一个采购单支持分笔付款。不同类型内部求和，拒绝仅凭总额自动确认。"""
    issues, totals = [], {}
    for kind in TYPES:
        group = [d for d in docs if d["kind"] == kind]
        if not group:
            issues.append(f"缺少{kind}凭证")
        elif any(not d["cents"] for d in group):
            issues.append(f"请补录{kind}金额")
        else:
            value = sum(d["cents"] for d in group)
            totals[kind] = value
            if value != request["cents"]:
                issues.append(
                    f"{kind}合计与采购金额相差 ¥{abs(value - request['cents']) / 100:.2f}"
                )
    if any(d["kind"] not in TYPES for d in docs):
        issues.append("有凭证尚未分类")
    if len({d["ref"].strip().upper() for d in docs if d["ref"]}) > 1:
        issues.append("订单编号不一致，请核对关联")
    if len({d["merchant"].strip().lower() for d in docs if d["merchant"]}) > 1:
        issues.append("商户名称不同，请核对收款主体")
    missing_refs = [d["id"] for d in docs if not (d["ref"] or "").strip() and "id" in d]
    refs = [d["ref"] for d in docs if (d["ref"] or "").strip()]
    match = (
        "需核对"
        if issues
        else "同一订单号"
        if len(refs) == len(docs)
        else "金额相符，需人工确认关联"
    )
    return {"issues": issues, "totals": totals, "match": match, "missing_refs": missing_refs}


def tokens(text):
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text.lower())
    return [
        piece
        for w in words
        for piece in (
            [w] if w.isascii() or len(w) == 1 else [w[i : i + 2] for i in range(len(w) - 1)]
        )
    ]


def search(rows, query, limit=4):
    """本地 BM25，按文档版本、页码与段落保留出处。"""
    chunks = []
    for row in rows:
        for i, page in enumerate(row["text"].split("\f"), 1):
            for j in range(0, len(page), 360):
                body = page[j : j + 420].strip()
                if body:
                    chunks.append((row, i, j, body, Counter(tokens(body))))
    from .retrieval import rank

    return rank(bm25_hits(chunks,query), query, limit)


def bm25_hits(chunks,query):
    if not chunks:
        return []
    n = len(chunks)
    avg = sum(sum(c[-1].values()) for c in chunks) / n or 1
    terms = set(tokens(query))
    df = Counter(k for c in chunks for k in terms.intersection(c[-1]))
    hits = []
    for row, i, j, body, tf in chunks:
        score = sum(
            math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            * tf[t]
            * 2.2
            / (tf[t] + 1.2 * (0.25 + 0.75 * sum(tf.values()) / avg))
            for t in terms.intersection(tf)
        )
        hits.append(
            {
                "method": "BM25",
                "source": row["title"],
                "version": row["version"],
                "page": i,
                "offset": j,
                "text": body,
                "score": round(score, 4),
            }
        )
    return hits


def digest(raw):
    return hashlib.sha256(raw).hexdigest()
