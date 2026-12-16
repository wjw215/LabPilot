"""Section boundaries and page-local provenance for policy retrieval."""
import re

NUMBER = r"[一二三四五六七八九十百零〇两0-9]+"
HEADING = re.compile(
    rf"^(?:#{{1,6}}\s+|第{NUMBER}(?:章|节|部分)|{NUMBER}、|"
    r"\d+(?:\.\d+)+\s*[^\d.元%]|\d+[.．]?\s+[^\d]|关于)"
)
ARTICLE = re.compile(rf"^第{NUMBER}条")
SHORT = re.compile(r"^[^，。！？；：、,;:•➢]{2,36}$")


def headings(body, *, compact=False, slides=False):
    """Detect titles before whitespace removal. Offsets refer to the stored text."""
    lines = body.splitlines(keepends=True)
    result = []
    offset = 0
    for line in lines:
        title = line.strip()
        if title:
            at = offset if compact else offset + len(line) - len(line.lstrip())
            label = re.sub(r"\s+", "", title) if compact else title
            article = ARTICLE.match(title)
            if article:
                result.append((at, article[0]))
            elif not slides and len(title)<=64 and HEADING.match(title) and not title.endswith(tuple("。！？；")):
                result.append((at, label))
        offset += len(re.sub(r"\s+", "", line)) if compact else len(line)
    if not slides and not result and len(lines)>1:
        first = lines[0].strip()
        if SHORT.fullmatch(first) and lines[1].lstrip().startswith(("•","➢")):
            result.append((0,first))
    # Slide decks sometimes put the section name below the screenshot.
    if slides:
        nonempty = [re.sub(r"\s+", "", s) for s in lines if s.strip()]
        if nonempty:
            first,last=nonempty[0],nonempty[-1]
            if HEADING.match(last) and len(last)<=24 and not last.endswith("。"):
                return [(0,last)]
            if SHORT.fullmatch(first) or HEADING.match(first) or first.endswith("："):
                return [(0,first[:36])]
            if SHORT.fullmatch(last):
                return [(0,last)]
            # Unlabelled slides don't imply continuation of the previous topic.
            return [(0,"")]
    return result


def sections(row):
    """Collect page slices until the next distinct title. Never cross an omitted page."""
    label = ""
    pieces = []
    for number,body in enumerate(row['text'].split('\f'),1):
        if not body.strip():
            if pieces:
                yield label,pieces
            label,pieces = "",[]
            continue
        marks = row['headings'].get(str(number),[]) if 'headings' in row else headings(body)
        start = 0
        for offset,title in marks:
            if title and title == label and offset == 0:
                continue
            if body[start:offset].strip():
                pieces.append((number,start,body[start:offset]))
            if pieces and not (len(pieces)==1 and pieces[0][2].strip()==label and pieces[0][0]==number):
                yield label,pieces
                pieces=[]
            label,start = title,offset
        if body[start:].strip():
            pieces.append((number,start,body[start:]))
    if pieces:
        yield label,pieces


def paragraph_offsets(body, *, compact=False):
    """Keep page-local positions even when PDF layout whitespace is discarded."""
    offset=0
    previous=""
    blank=False
    for line in body.splitlines(keepends=True):
        content=line.strip()
        if content:
            if previous and (blank or line.startswith(("  ","\t","\u3000"))
                             or previous.endswith(tuple("。！？；.!?;"))
                             or re.match(r"(?:[•➢●]|[-*]\s|[（(]\d+[）)])",content)):
                yield offset
            previous=content
        blank=not content
        offset+=len(re.sub(r"\s+","",line)) if compact else len(line)


def paragraph_windows(text, cuts, windows, size, overlap, boundary):
    """Pack complete paragraphs; only long standalone paragraphs need overlap."""
    if not 0 <= overlap < size <= 440:
        raise ValueError("bad window")
    start=last=0
    for end in sorted(set(cuts)|{len(text)}):
        if end-start>size and last>start:
            yield start,text[start:last]
            start=last
        if end-start>size:
            for offset,part in windows(text[start:end],size,overlap,boundary):
                yield start+offset,part
            start=end
        last=end
    if start<len(text):
        yield start,text[start:]


def chunk_sections(rows, windows, size, overlap, boundary, *, pack_paragraphs=True):
    for row in rows:
        for heading,pieces in sections(row):
            text = '\n'.join(t for _,_,t in pieces)
            ranges = []
            cuts = []
            pos = 0
            for page,offset,part in pieces:
                ranges.append((page,offset,pos,pos+len(part)))
                if "paragraphs" in row:
                    points=row["paragraphs"].get(str(page),())
                    cuts.extend(pos+x-offset for x in points if offset<x<offset+len(part))
                else:
                    cuts.extend(pos+x for x in paragraph_offsets(part))
                if part.rstrip().endswith(tuple("。！？；.!?;")) and pos+len(part)+1<len(text):
                    cuts.append(pos+len(part)+1)
                pos += len(part)+1
            if cuts and text[:cuts[0]].strip()==heading:
                cuts.pop(0)
            if not pack_paragraphs:
                cuts=[]
            for start,part in paragraph_windows(text,cuts,windows,size,overlap,boundary):
                if not part.strip():
                    continue
                spans = []
                for page,offset,lo,hi in ranges:
                    a,b = max(start,lo),min(start+len(part),hi)
                    if a<b and text[a:b].strip():
                        spans.append(dict(page=page,offset=offset+a-lo,start=a-start,end=b-start))
                yield dict(source=row['title'],version=row['version'],heading=heading,
                           page=spans[0]['page'],offset=spans[0]['offset'],text=part,
                           pages=list(dict.fromkeys(s['page'] for s in spans)),spans=spans)
