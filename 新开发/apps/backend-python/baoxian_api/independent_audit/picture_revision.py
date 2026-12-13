"""Candidate-only corrections from embedded image objects and native text."""
from hashlib import sha256
from io import BytesIO
import json
import re

import numpy as np
import pdfplumber
from PIL import Image
from pypdf import PdfReader


def _split(page, table):
    # Read the embedded bitmap at original resolution, without PDFium.
    if len(page.images) != 1:
        raise ValueError('ambiguous image objects')
    raw = page.images[0].image.convert('RGBA')
    white = Image.new('RGBA', raw.size, 'white')
    white.alpha_composite(raw)
    ink = np.asarray(white.convert('L')) < 165
    left, top, right, end = table['bbox']
    if abs(raw.width/raw.height / ((right-left)/(end-top)) - 1) > .03:
        raise ValueError('image aspect mismatch')
    last = round((table['y_edges'][2]-top)*raw.height/(end-top))
    # A header divider must run across EVERY cell with a multi-column parent.
    columns = []
    for j,cell in enumerate(table['grid'][0]):
        if isinstance(cell,list) and cell[2]>1:
            a,b = [round((table['x_edges'][k]-left)*raw.width/(right-left)) for k in (j,j+cell[2])]
            columns.append(ink[3:last-3,a+2:b-2].mean(axis=1))
    if not columns:
        raise ValueError('no merged groups')
    bands = np.flatnonzero(np.min(columns,axis=0)>.85)
    if not bands.size or np.any(np.diff(bands)>1):
        raise ValueError('split needs review')
    return top + (float(bands.mean())+3.5)*(end-top)/raw.height


def revise_picture(data, candidate):
    original = json.loads(candidate)
    if sha256(data).hexdigest()!=original['source_sha256']:
        raise ValueError('source mismatch')
    doc = PdfReader(BytesIO(data))
    changes = []
    with pdfplumber.open(BytesIO(data)) as text:
        for table in original['tables']:
            if 'ocr_cell_evidence' not in table:
                continue
            tid = table['table_id']
            review = table['illustration_review']
            ctx = review['context']
            anchor = ctx['scenario_source_page']
            if not 1<=anchor<=table['page'] or table['page']-anchor>1:
                raise ValueError('invalid scenario page')
            page = text.pages[anchor-1]
            if anchor==table['page']:
                page = page.crop((0,0,page.width,table['bbox'][1]))
            lines = ''.join(page.extract_text().split())
            people = re.findall(r'(女士|先生)[（(](\d+)周岁[）)]为自己投保',lines)
            if len(people)==1 and int(people[0][1])==ctx['age'] and not ctx.get('sex'):
                ctx['sex'] = '女' if people[0][0]=='女士' else '男'
                changes.append([tid,'sex',anchor,people[0][0]])
            if review.get('header_rows_synthesized_for_display') and table['header_rows']==[0,1]:
                try:
                    split = _split(doc.pages[table['page']-1],table)
                except ValueError:
                    continue
                changes.append([tid,'header',table['y_edges'][1],split,ctx.get('header_grid_rows')])
                table['y_edges'][1] = split
                ctx['header_grid_rows'] = 2
                review['header_rows_synthesized_for_display'] = False
                review['header_edge_method'] = 'embedded_bitmap'
    return dict(schema='picture-audit-candidate-v1',source_sha256=original['source_sha256'],
                input_sha256=sha256(candidate).hexdigest(),page_count=original['page_count'],
                tables=original['tables'],changes=changes)
