"""Retain geometric clause and premium-table axes as supplements, with review flags."""
from common import *
import pypdfium2 as pdf
from unicodedata import normalize
from collections import defaultdict,Counter
def compact(s):return ''.join(normalize('NFKC',str(s)).split())
def terms(i):
    f=prod(i)/'terms.layout.json.gz'
    layout=read(f)
    idx=defaultdict(list)
    for block in layout['blocks']:idx[block['page_number']].append(block)
    hits=[]
    detected=[]
    skipped=[]
    with pdf.PdfDocument(str(input_file(i,'terms')))as doc:
        for n,blocks in idx.items():
            if any(compact(r['raw_text']) in ('目录','条款目录')for r in blocks):continue
            pg=doc[n-1]
            text=pg.get_textpage()
            for block in blocks:
                if block.get('semantic_role') in ('table_of_contents','table_cell_evidence','numbered_catalog'):continue
                raw=compact(block['normalized_text'])
                x,y,a,z=block['native_bounding_box']
                if not re.fullmatch(r'[1-9]\d?\.\d{1,2}(?:\.\d+)?',raw) or x>pg.get_width()*.28:continue
                opts=[]
                for right in blocks:
                    l,b,r,t=right['native_bounding_box']
                    if not 1<l-a<(z-y)*9 or abs((t+b-z-y)/2)>(z-y)*.6:continue
                    label=compact(right['normalized_text'])
                    if not re.fullmatch(r'[\u4e00-\u9fff()、与“”/「」]{2,28}',label):continue
                    opts.append((l,right))
                if not opts:continue
                _,chosen=min(opts,key=lambda v:v[0])
                l,u,b,v=chosen['native_bounding_box']
                if b>pg.get_width()*.57:continue
                title=compact(chosen['raw_text'])
                source=compact(text.get_text_bounded(x-1,pg.get_height()-max(z,v)-1,b+1,pg.get_height()-min(y,u)+1))
                if raw not in source or title not in source:
                    skipped.append([n,raw,title,source]);continue
                hits.append(dict(page=n,number=raw,heading_start=title,bbox=[x,min(y,u),b,max(z,v)],original=source,
                                 block_ids=[block['block_id'],chosen['block_id']]))
            text.close()
            pg.close()
    hits.sort(key=lambda r:(r['page'],r['bbox'][1]))
    original=[r for r in layout['sections'] if r['heading']]
    duplicate=[k for k,v in Counter(r['number']for r in hits).items()if v>1]
    dump(prod(i)/'terms.anchors.json',dict(source_sha256=layout['source_sha256'],saved_sections=len(original),side_headings=hits,review=skipped,duplicates=duplicate))
    return len(original),len(hits)
def cell(c):return compact(c[0]) if isinstance(c,list) else ''
def rate(i):
    f=prod(i)/'rate.layout.json.gz'
    layout=read(f)
    records=[]
    tables={}
    last=None
    for t in layout['tables']:
        table=t['table_id']
        grid=t['grid']
        width=t['column_count']
        height=t['row_count']
        flags=[]
        enum=bool(grid and width>=5 and '保险期间' in cell(grid[0][0]) and
                  any('投保年龄' in cell(c) for c in grid[0][:4]) and
                  any('保单年度' in cell(c) for c in grid[0][4:]))
        first=1 if enum else None
        if not enum:
            for n,row in enumerate(grid):
                if cell(row[0]).isdigit() and sum(bool(re.fullmatch(r'[0-9,.]+',cell(c))) for c in row[1:])>=1:
                    first=n;break
        if first is None:
            flags.append('body_start_unclear')
            first=height
        prefixes=[]
        paths=[[]for _ in range(width)]
        for r,line in enumerate(grid[:first]):
            for c,entry in enumerate(line):
                if not isinstance(entry,list)or not cell(entry):continue
                raw,span,cols=entry
                if cols==width:
                    prefixes.append(raw);continue
                if r+span>first:flags.append('header_crosses_body')
                for j in range(c,min(c+cols,width)):
                    paths[j].append(raw)
        prev=tables.get(t.get('continuation_of'))
        parent=None
        if first==0 and prev and len(prev['column_paths'])==width:
            parent=prev['table_id']
            paths=prev['column_paths']
        if first==0 and not prev and last and last['page']+1==t['page'] and width<=len(last['column_paths']):
            earlier=last['first_column'][-1]
            opening=cell(grid[0][0])
            aligned=all(abs(a-b)<=2.25 for a,b in zip(last['x_edges'],t['x_edges']))
            printed=''.join(compact(c['text'])for c in layout['contexts'] if c['page']==t['page'] and c['bbox'][1]<t['bbox'][1])
            prefix=width==len(last['column_paths']) or ('投保年龄'in printed and all(compact(p[0]) in printed for p in last['column_paths'][1:width] if p))
            if not aligned and width<len(last['column_paths']) and width>=5:
                # Some extracts crop the left label and right all-blank bands.
                # Require exact printed payment groups, the sex columns at their
                # actual x positions, and the same internal data separators.
                labels=[q for q in layout['contexts'] if q['page']==t['page'] and q['bbox'][1]<t['bbox'][1]]
                matched=[]
                for j in range(1,width):
                    left,right=t['x_edges'][j:j+2]
                    prev_path=last['column_paths'][j]
                    matched.append(bool(prev_path and compact(prev_path[0]) in printed and
                                       any(compact(r['text'])==compact(prev_path[-1]) and left<(r['bbox'][0]+r['bbox'][2])/2<right for r in labels)))
                aligned=all(matched) and all(abs(a-b)<=2.25 for a,b in zip(last['x_edges'][2:],t['x_edges'][2:]))
            if aligned and prefix and earlier.isdigit() and opening.isdigit() and int(opening)==int(earlier)+1:
                parent=last['table_id']
                paths=last['column_paths'][:width]
        if not any(paths):flags.append('header_not_linked')
        years=[cell(row[0])for row in grid[first:]]
        if enum:
            coords=[tuple(cell(x) for x in row[:4]) for row in grid[first:]]
            if len(set(coords))!=len(coords) or any(not all(a) for a in coords):flags.append('check_condition_axis')
        else:
            if any(not k.isdigit() for k in years):flags.append('mixed_row_axis')
            if years and all(y.isdigit()for y in years) and any(int(b)!=int(a)+1 for a,b in zip(years,years[1:])):flags.append('verify_row_breaks')
        ctx=[dict(page=c['page'],text=c['text'],bbox=c.get('bbox'))for c in layout['contexts']if c['page']==t['page'] and
             (not c.get('relations') or any(r['table_id']==table for r in c['relations']))]
        rec=dict(table_id=table,page=t['page'],bbox=t['bbox'],native_header=t['header_rows'],header_depth=first,
                 title_rows=prefixes,column_paths=paths,first_column=years,context=ctx,inherited_from=parent,checks=sorted(set(flags)))
        rec.update(x_edges=t['x_edges'],axis_kind='condition_columns' if enum else 'row_labels')
        if enum:rec['condition_columns']=coords
        records.append(rec);tables[table]=rec
        last=rec
    dump(prod(i)/'rate.axes.json',dict(source_sha256=layout['source_sha256'],tables=records,semantic_approval=False))
    return len(records),sum(bool(x['checks'])for x in records)
if __name__=='__main__':
    for i in products():
        try:
            print(i,terms(i),rate(i))
        except Exception as ex:
            print(i,'error',repr(ex)[:200])

