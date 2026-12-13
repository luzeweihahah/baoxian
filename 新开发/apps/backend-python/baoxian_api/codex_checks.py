"""Checks of frozen independent evidence. No model calls and no candidate-generated reference."""
from contextlib import closing
from decimal import Decimal
import gzip
from io import BytesIO
import re
from unicodedata import normalize
from hashlib import sha256
import json
import sqlite3

from .agent_runtime.numeric_table_model import iter_observations


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(',', ':')).encode()


def digest(body):
    return sha256(body).hexdigest()


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _slot(cell):
    page, box = cell['page'], cell['bbox']
    from math import isfinite
    require(type(page) is int and page > 0 and len(box) == 4 and box[0] < box[2] and box[1] < box[3]
            and all(type(x) in (int,float) and isfinite(x) for x in box),
            'invalid_reference_slot')
    require(cell['conditions'] and cell['measure'] and all(v is not None for v in cell['conditions'].values()),
            'incomplete_business_key')
    key = encode([cell['conditions'], cell['measure']])
    status, value = cell['status'], cell['value']
    if status == 'value':
        require(isinstance(value, str) and Decimal(value).is_finite(), 'invalid_amount')
    else:
        require(status in ('missing','blank','not_applicable') and value is None, 'unknown_amount')
        if status == 'not_applicable':
            require(cell.get('raw') and not re.search(r'[0-9#]', cell['raw']), 'invalid_na_marker')
            value = 'marker:' + cell['raw'].strip()
    return key, page, *box, value


def verify_original_values(data, reference):
    """Reread the blind reviewer's rectangles from original glyphs. Require page order."""
    import pdfplumber
    from collections import defaultdict
    with pdfplumber.open(BytesIO(data)) as pdf, gzip.open(reference, 'rt', encoding='utf8') as stream:
        page_no = 0
        total = 0
        for line in stream:
            cell = json.loads(line)
            _, page, x0, y0, x1, y1, value = _slot(cell)
            require(page_no <= page <= len(pdf.pages), 'invalid_page_order')
            if page > page_no:
                page_no = page
                bands = defaultdict(list)
                obj = pdf.pages[page-1]
                for c in obj.dedupe_chars(tolerance=.1).chars:
                    x, y = (c['x0']+c['x1'])/2, (c['top']+c['bottom'])/2
                    bands[int(y//8)].append((x,y,c['text']))
                width, height = obj.width, obj.height
                obj.close()
            require(-1 <= x0 < x1 <= width+1 and -1 <= y0 < y1 <= height+1,'rectangle_outside_page')
            chars = sorted((x,y,c) for b in range(int(y0//8),int(y1//8)+1)
                           for x,y,c in bands[b] if x0 <= x < x1 and y0 <= y < y1)
            raw = normalize('NFKC',''.join(c for _,_,c in chars)).strip().replace('−','-')
            if value is None:
                ok = not raw or (re.fullmatch(r'#+', raw) and cell.get('raw') == raw)
            elif value.startswith('marker:'):
                ok = raw == value[7:]
            else:
                ok = re.fullmatch(r'[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?',raw)
                ok = ok and Decimal(raw.replace(',','')) == Decimal(value)
                total += 1
            require(ok, f'original_amount_ambiguous page={page} bbox={cell["bbox"]}')
        require(total > 0, 'no_readable_amounts')


def check_numeric(reference, result, page_count):
    """Disk-backed unique indices in both directions, including empty positions."""
    require(result['status'] == 'complete' and not result['unresolved'], 'unresolved_numeric')
    counts = dict(amounts=0, blanks=0)
    with closing(sqlite3.connect('')) as db:
        db.execute('CREATE TABLE slots (k BLOB PRIMARY KEY,p,x,y,r,b,v, UNIQUE(p,x,y,r,b))')
        db.execute('CREATE TABLE seen (p,x,y,r,b, PRIMARY KEY(p,x,y,r,b))')
        with gzip.open(reference, 'rt', encoding='utf8') as handle:
            for line in handle:
                row = _slot(json.loads(line))
                require(row[1] <= page_count, 'invalid_reference_page')
                db.execute('INSERT INTO slots VALUES(?,?,?,?,?,?,?)', row)
        for cell in iter_observations(result):
            require(not cell.get('unknown_conditions') and not cell.get('candidates'), 'ambiguous_cell')
            k, page, *box, amount = _slot({**cell, **cell['source']})
            db.execute('INSERT INTO seen VALUES(?,?,?,?,?)', [page, *box])
            target = db.execute('SELECT p,x,y,r,b,v FROM slots WHERE k=?', (k,)).fetchone()
            location = f'page={page} bbox={box}'
            require(target and page == target[0] and all(abs(a-b) <= .25 for a,b in zip(box, target[1:5])),
                    'missing_duplicate_or_displaced_key ' + location)
            expected = target[-1]
            require(amount == expected or (amount is not None and expected is not None
                    and not amount.startswith('marker:') and not expected.startswith('marker:')
                    and Decimal(amount) == Decimal(expected)),
                    'amount_or_blank_mismatch ' + location)
            if amount is not None and amount.startswith('marker:'):
                counts['markers'] = counts.get('markers', 0) + 1
            else:
                counts['blanks' if amount is None else 'amounts'] += 1
            db.execute('DELETE FROM slots WHERE k=?', (k,))
        require(counts['amounts'] and not db.execute('SELECT 1 FROM slots LIMIT 1').fetchone(),
                'missing_numeric_cells')
    return counts


def check_text(reference, layout, mode, scopes):
    """Also compare the external reviewer's meanings, independently of labels.facts()."""
    if mode == 'sections':
        require(layout['document_type'] == 'terms', 'wrong_document_mode')
        sections = [[s['page_start'], s['page_end'], s['heading'], s['clause_number']]
                    for s in layout['sections']]
        require(sections and sections == reference['sections'], 'clause_structure_mismatch')
        return {'sections': len(sections)}
    require(layout['document_type'] == 'brochure', 'wrong_document_mode')
    if mode == 'native':
        from .independent_audit.compare import check_frozen
        from .independent_audit.candidate import adapt
        tables, errors = adapt(layout)
        require(not errors, f'invalid_illustration {errors[:2]}')
        meanings = [[t['page'], t['facts'], t['paths']] for t in tables]
        check = check_frozen
    elif mode == 'picture':
        from .independent_audit.picture_check import check_picture, _read_grid
        tables = [_read_grid(t, []) for t in layout['tables'] if 'illustration_review' in t]
        meanings = [[t['page'], t['case'], t['paths']] for t in tables]
        check = check_picture
    else:
        raise ValueError('unsupported_review_mode')
    body = encode(reference)
    report = check(body, digest(body), encode(layout))
    require(report['status'] == 'pass', f"illustration_failed {report['issues'][:3]}")
    require(encode(meanings) == encode(scopes['tables']), 'external_case_or_column_mismatch')
    return report['counts']
