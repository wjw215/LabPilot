"""Isolated interpreter for PDF/image parsing. No model or mailbox credentials."""
import json
import sys
from pathlib import Path

if __name__ == "__main__":
    if sys.platform != "win32":
        import resource
        resource.setrlimit(resource.RLIMIT_CPU,(30,35))
        resource.setrlimit(resource.RLIMIT_CORE,(0,0))
        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS,(1024**3,1024**3))
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from labpilot.domain import LIMIT, extract
    from fastapi import HTTPException
    try:
        raw=sys.stdin.buffer.read(LIMIT+1)
        if sys.argv[1]==".policy":
            from io import BytesIO
            from pypdf import PdfReader
            from labpilot.domain import require
            pdf = PdfReader(BytesIO(raw))
            require(not pdf.is_encrypted and 0 < len(pdf.pages) <= 500,"制度 PDF 需要未加密且不超过 500 页")
            pages = []
            total = 0
            for page in pdf.pages:
                text = (page.extract_text() or "").replace("\f","\n")
                total += len(text)
                require(total <= 2000000,"制度文本超过 200 万字符")
                pages.append(text)
            require(any(p.strip() for p in pages),"制度 PDF 无可提取文字，请先进行 OCR")
            method = "PDF 文本"
        elif sys.argv[1]==".xlsx":
            from labpilot.local.sheets import read
            pages,method=read(raw)
        else:
            pages, method = extract("item"+sys.argv[1],raw)
        print(json.dumps({"pages":pages,"method":method},ensure_ascii=False))
    except HTTPException as exc:
        print(json.dumps({"error":exc.detail}))
