"""Compare independently extracted native text layers per page, and check internal section references."""
from common import *
from unicodedata import normalize
import pypdfium2 as pdf
from collections import Counter
def clean(text):
    return ''.join(c for c in normalize('NFKC',text).casefold() if c.isalnum() or c in '%‰')
def audit(i):
    body=input_file(i,'terms')
    p=prod(i)
    layout=read(p/'terms.layout.json.gz')
    rec=read(p/'terms.parse.json')
    check(sha(body)==layout['source_sha256']==rec['source_sha256'] and sha(p/'terms.layout.json.gz')==rec['layout_gz_sha256'],'layout changed')
    blocks={r['block_id']:r for r in layout['blocks']}
    sections={r['section_id']:r for r in layout['sections']}
    problems=[]
    if len(blocks)!=len(layout['blocks']) or len(sections)!=len(layout['sections']):problems.append(['duplicate_id'])
    if not sections:problems.append(['no_section'])
    if not layout['chunks']:problems.append(['no_chunk'])
    pages=[]
    with pdf.PdfDocument(str(body)) as d:
        check(len(d)==len(layout['pages'])==layout['page_count'],i)
        for n,meta in enumerate(layout['pages'],1):
            check(meta['page_number']==n,i)
            page=d[n-1]
            tp=page.get_textpage()
            raw=tp.get_text_range(0,tp.count_chars()) if tp.count_chars() else ''
            pdf_text=clean(raw)
            output=clean(meta['raw_text'])
            source=Counter(pdf_text)
            missing=source-Counter(output)
            added=Counter(output)-source
            pages.append(dict(page=n,pdfium=len(pdf_text),parsed=len(output),missing=missing.total(),added=added.total(),
                 first_absent=missing.most_common(6),first_extra=added.most_common(6),raw_status=meta.get('status')))
            if not pdf_text or not output or meta['status'] in ('failed','needs_ocr'):problems.append(['empty_or_failed',n])
            tp.close()
            page.close()
    for sid,r in sections.items():
        if not(1<=r['page_start']<=r['page_end']<=len(pages)):problems.append(['page_range',sid])
        if r.get('parent_id') and r['parent_id'] not in sections:problems.append(['missing_parent',sid])
        if any(b not in blocks for b in r['block_ids']):problems.append(['dangling_block',sid])
    result=dict(source=rec['source_sha256'],layout_gz_sha256=rec['layout_gz_sha256'],pages=pages,
        sections=len(sections),chunks=len(layout['chunks']),structural_issues=problems,source_characters=sum(t['pdfium'] for t in pages),
        missing=sum(t['missing'] for t in pages),extra=sum(t['added'] for t in pages),
        exact_multiset_pages=sum(bool(t['pdfium']) and t['missing']==t['added']==0 for t in pages))
    dump(p/'terms.audit.json',result)
    print(i,len(pages),len(sections),len(problems),result['missing'],result['extra'])
for i in products():
    try:audit(i)
    except Exception as ex:print(i,'error',repr(ex)[:150])

