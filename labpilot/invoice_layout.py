"""Reassemble text rows in digital invoices whose labels precede all values."""
import re


def invoice_rows(fragments, original):
    if not re.search(r"发\s*票\s*号",original) or not re.search(r"价\s*税\s*合\s*计",original):
        return original
    rows=[]
    for x,y,text in sorted(fragments,key=lambda f:(-f[1],f[0])):
        if not rows or rows[-1][0]-y>3:
            rows.append((y,[]))
        rows[-1][1].append((x,text))
    result=[]
    for y,columns in rows:
        columns.sort()
        # Label a name only when its own column has an explicit vertical role marker.
        for i,(x,label) in enumerate(columns):
            if label.rstrip("：:")!="名称":
                continue
            markers={word for left,top,word in fragments
                     if 0<x-left<32 and abs(y-top)<18 and word in ("购","销")}
            if len(markers)==1:
                role="销售方" if "销" in markers else "购买方"
                columns[i]=(x,"\n"+role+label)
        result.append(" ".join(value for _,value in columns))
    layout="\n".join(result)
    return layout if re.search(r"发票号码\s*[:：]?\s*\d",layout) else original


def page_text(page):
    fragments=[]
    def collect(text,cm,tm,font,size):
        value=text.strip()
        if value and len(fragments)<5000:
            x=tm[4]*cm[0]+tm[5]*cm[2]+cm[4]
            y=tm[4]*cm[1]+tm[5]*cm[3]+cm[5]
            fragments.append((x,y,value))
    original=page.extract_text(visitor_text=collect) or ""
    if len(fragments)>=5000 or len(original)>12000:
        return original[:12000]
    return invoice_rows(fragments,original)[:12000]
