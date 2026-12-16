"""Read scalar values from small XLSX workbooks without executing formulas."""
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import re
from ..domain import require


def read(raw):
    with ZipFile(BytesIO(raw)) as book:
        require(len(book.infolist())<=500 and sum(f.file_size for f in book.infolist())<=20*1024**2,
                "工作簿过大，请按账期拆分")
        def xml(path):
            text=book.read(path).decode("utf-8-sig")
            require("<!" not in text,"工作表包含不支持的 XML 声明")
            return ET.fromstring(text)
        shared=[]
        if "xl/sharedStrings.xml" in book.namelist():
            shared=["".join(t.text or "" for t in si.iterfind(".//{*}t")) for si in xml("xl/sharedStrings.xml")]
        pages=[]
        for filename in sorted(book.namelist()):
            if not re.fullmatch(r"xl/worksheets/sheet\d+\.xml",filename):
                continue
            lines=[]
            for row in xml(filename).iterfind(".//{*}row"):
                require(len(lines)<5000,"表格超过 5000 行，请拆分")
                values=[]
                for cell in row.findall("{*}c"):
                    ref=re.match("[A-Z]+",cell.get("r",""))
                    col=0
                    for ch in ref[0] if ref else "":
                        col=col*26+ord(ch)-64
                    require(col<=256,"工作表列数过多")
                    values.extend([""]*max(0,col-1-len(values)))
                    v=cell.findtext("{*}v","")
                    if cell.get("t")=="s":
                        v=shared[int(v)]
                    elif cell.get("t")=="inlineStr":
                        v=cell.findtext("{*}is/{*}t","")
                    values.append(v.replace("\t"," ").replace("\n"," "))
                lines.append("\t".join(values))
            pages.append("\n".join(lines))
        require(pages and sum(map(len,pages))<=500000,"仅支持小型 XLSX 数据表")
        return pages,"XLSX"
