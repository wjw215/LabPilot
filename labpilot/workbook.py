"""Minimal OOXML workbook with typed amounts and inert inline strings."""
import io
import re
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZIP_DEFLATED

SS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"


def workbook(case):
    buf = io.BytesIO()
    heading="核算金额（元）" if case["category"] in ("API 服务","云算力","差旅") else "采购实付（元）"
    rows = [["单据","事项","申请人","类别",heading,"用途"],
            [f"LP-{case['id']:03}",case["title"],case["name"],case["category"],case["cents"],case["note"]],
            ["凭证类型","商户","订单号","发票号码","凭证金额（元）","原件路径"]]
    for d in case["docs"]:
        rows.append([d["kind"],d["merchant"],d["ref"],d["number"],d["cents"],
                     f"{d['kind']}/{d['id']}-{d['name']}"])
    def cell(col,i,value):
        pos = f'{col}{i}'
        if isinstance(value,int):
            return f'<c r="{pos}"><v>{value//100}.{value%100:02}</v></c>'
        text = escape(re.sub(r'[\x00-\x08\x0b-\x1f]', '', value or ""))
        return f'<c r="{pos}" t="inlineStr"><is><t>{text}</t></is></c>'
    xml = "".join(f'<row r="{i}">'+''.join(cell(k,i,v) for k,v in zip("ABCDEF",r))+'</row>'
                  for i,r in enumerate(rows,1))
    def rel(kind,path):
        return f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{REL}/{kind}" Target="{path}"/></Relationships>'
    with ZipFile(buf,"w",ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml",'''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>''')
        z.writestr("_rels/.rels",rel("officeDocument","xl/workbook.xml"))
        z.writestr("xl/_rels/workbook.xml.rels",rel("worksheet","worksheets/sheet1.xml"))
        z.writestr("xl/workbook.xml",f'<workbook xmlns="{SS}" xmlns:r="{REL}"><sheets><sheet name="报销明细" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/worksheets/sheet1.xml",f'<worksheet xmlns="{SS}"><cols><col min="1" max="5" width="24" customWidth="1"/><col min="6" max="6" width="48" customWidth="1"/></cols><sheetData>{xml}</sheetData></worksheet>')
    return buf.getvalue()
