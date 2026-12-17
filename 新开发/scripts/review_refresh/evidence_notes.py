"""Reviewed zero-based [start,stop) lines of each pinned raw page, grouped by example.
The page anchor separates otherwise identical table names. A single group applies to
all examples (shared endnotes). Text and block ids always come from the layout.
"""
import re
import unicodedata

SPANS = {
    17: [[(7,15,26)]],
    214: [[(8,0,18)],[(9,0,18)]],
    215: [[(7,9,24),(8,0,7)]],
    220: [[(7,11,22),(8,0,12)]],
    264: [[(7,29,34),(8,0,3)],[(9,28,36)]],
    16: [[(8,0,13)]], 20: [[(8,15,30)]],
    23: [[(7,15,23)],[(9,26,32),(10,0,6)]],
    112: [[(5,24,29)]], 114: [[(6,4,9)]], 115: [[(7,5,10)]],
    122: [[(7,8,13)]], 162: [[(7,29,37)]], 163: [[(7,43,45),(8,0,8)]],
    164: [[(5,29,37)]], 165: [[(5,16,23)]], 167: [[(9,14,24)]],
    213: [[(6,10,23)]], 217: [[(9,0,29)]],
    262: [[(6,22,28)],[(7,23,29)]],
    265: [[(8,28,38)],[(9,32,42)]],
    268: [[(6,25,29),(7,0,2)],[(8,29,31),(9,0,6)]],
    315: [[(4,3,5)]], 316: [[(3,24,26)]], 317: [[(5,26,27)]],
    360: [[(5,40,48),(6,1,3)]], 363: [[(6,35,43)]], 364: [[(6,20,33)]],
    411: [[(4,16,32)]], 412: [[(4,15,31)]], 415: [[(4,43,45),(5,1,14)]],
}


def note_groups(pid, layout, tables):
    groups = SPANS[pid]
    if len(groups)>1 and len(groups)!=len(tables):
        raise ValueError(('ambiguous note groups',pid))
    out = []
    compact = lambda t: ''.join(unicodedata.normalize('NFKC',t).split())
    for index, spans in enumerate(groups):
        notes = []
        for page,start,stop in spans:
            lines = layout.pages[page]['raw_text'].splitlines()
            assert 0 <= start < stop <= len(lines)
            text = '\n'.join(lines[start:stop])
            assert not re.search(r'(?m)^\d+\s+\d+\s+\d+',text)
            blocks = [b for b in layout.blocks.values() if b['page_number']==page and b['raw_text'].strip()]
            # Require a unique, contiguous run covering the entire note. A substring
            # match could accidentally include an identically named table header.
            rest = compact(text)
            anchors = []
            while rest:
                prefix = max((compact(b['raw_text']) for b in blocks
                              if rest.startswith(compact(b['raw_text']))),key=len)
                block, = [b for b in blocks if compact(b['raw_text'])==prefix]
                if anchors:
                    assert block['reading_order']==anchors[-1]['reading_order']+1
                anchors.append(block)
                rest = rest[len(prefix):]
            notes.append(dict(page=page,lines=[start,stop],text=text,
                              block_ids=[b['block_id'] for b in anchors]))
        scoped = [tables[index]] if len(groups)>1 else tables
        regions = sorted({r['page'] for t in scoped for r in t['regions']})
        if len(groups)>1:
            assert spans[0][0] in regions
        out.append(dict(table_pages=regions,case_ids=sorted({t['case_id'] for t in scoped}),
                        table_keys=sorted({t['table_key'] for t in scoped}),notes=notes))
    return out
