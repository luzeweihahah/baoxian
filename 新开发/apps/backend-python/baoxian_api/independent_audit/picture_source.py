"""Source-only, visually supervised recognition for ruled image tables.

The input to prepare() is PDF bytes. No OCR, candidate, layout or label parser.
"""
from hashlib import sha256
from decimal import Decimal
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw
import pypdfium2 as pdf


def _runs(mask):
    ids = np.flatnonzero(mask)
    return [(int(g[0]), int(g[-1])+1) for g in np.split(ids, np.where(np.diff(ids)>1)[0]+1) if len(g)]


def _edges(ink, axis):
    size = ink.shape[1-axis]
    edges = [(a+b-1)//2 for a, b in _runs(ink.mean(axis=axis) > .78)]
    if len(edges) < 3:
        raise ValueError('insufficient rules')
    if edges[0] > 4:
        edges.insert(0, 0)
    if edges[-1] < size-5:
        edges.append(size-1)
    if min(np.diff(edges)) < 10:
        raise ValueError('unresolved rule spacing')
    return edges


def _header(ink, xs, bottom):
    # One parent tier plus one leaf tier. Require each internal separator
    # to connect with its children, and keep the observed parent spans.
    ratios = ink[4:bottom-4].mean(axis=1)
    cuts = _runs(ratios > max(.40,.85*ratios.max()))
    if len(cuts) != 1:
        raise ValueError('uncertain header split')
    split = 4 + sum(cuts[0])//2
    bounds = [0]
    for j, x in enumerate(xs[1:-1], 1):
        strength = ink[4:split-3, x-2:x+3].mean(axis=0).max()
        if strength > .85:
            bounds.append(j)
        elif strength > .77:
            raise ValueError('ambiguous header edge')
    bounds.append(len(xs)-1)
    for a, b in zip(bounds, bounds[1:]):
        coverage = ink[split-2:split+3, xs[a]+3:xs[b]-2].mean(axis=1).max()
        if (b-a > 1 and coverage < .85) or (b-a == 1 and coverage > .65):
            raise ValueError('inconsistent header topology')
    return split, bounds


def _parts(cell, threshold):
    out = []
    for a, b in _runs((cell < threshold).any(axis=0)):
        fragment = cell[:, a:b]
        active = np.flatnonzero((fragment < threshold).any(axis=1))
        top, bottom = int(active[0]), int(active[-1])+1
        out.append((a, top, b, bottom))
    return out


def _segment(im, xs, ys):
    cells = [(x+4, y+4, r-3, b-3) for y, b in zip(ys[1:], ys[2:]) for x, r in zip(xs, xs[1:])]
    def attempt(threshold):
        parts = [[(x+a, y+c, x+d, y+e) for a, c, d, e in _parts(im[y:b, x:r], threshold)]
                 for x, y, r, b in cells]
        heights = [v-y for row in parts for _, y, _, v in row]
        if not heights:
            raise ValueError('no body ink')
        h = np.median(heights)
        cost = sum(not (.72*h <= v-y <= 1.25*h and .18*h <= u-x <= .93*h)
                   for row in parts for x, y, u, v in row)
        return cost, h, threshold, parts

    cost, h, threshold, parts = min(map(attempt, [150, 170, 190, 200]), key=lambda item: item[0])
    for k, cell in enumerate(parts):
        boxes = []
        for x, y, u, v in cell:
            if not .72*h <= v-y <= 1.25*h:
                raise ValueError('non-digit ink, inspect original cell')
            if u-x > .93*h:
                # Adjacent glyphs sometimes touch at a single pixel after scaling.
                lo, hi = x+int(.36*(u-x)), x+int(.64*(u-x))+1
                counts = (im[y:v, lo:hi] < threshold).sum(axis=0)
                if not len(counts) or counts.min() > 2:
                    raise ValueError('unresolved touching glyphs')
                cut = lo + int(counts.argmin())
                boxes.extend([(x,y,cut,v), (cut,y,u,v)])
            else:
                boxes.append((x,y,u,v))
        if not boxes or any(not .18*h <= r-x <= .93*h for x, _, r, _ in boxes):
            raise ValueError('blank or irregular cell, manual review required')
        parts[k] = boxes
    return threshold, parts


def _atlas(im, parts, path):
    boxes = [box for row in parts for box in row]
    glyphs = [im[y:v, x:u] for x,y,u,v in boxes]
    feature = np.stack([cv2.resize(g, (14, 21), interpolation=cv2.INTER_AREA) for g in glyphs])
    feature = feature.reshape(len(boxes), -1).astype(np.float32)
    # Deterministic farthest-first prototypes. Reviewers see EVERY occurrence,
    # so a cluster is not implicitly accepted by its similarity score.
    nearest = np.full(len(glyphs), np.inf)
    group = np.zeros(len(glyphs), np.int32)
    for k in range(min(len(glyphs), 36)):
        distance = np.square(feature - feature[nearest.argmax()]).sum(axis=1)
        group[distance < nearest] = k
        nearest = np.minimum(nearest, distance)
        if nearest.max() == 0:
            break
    rows = []
    for k in range(int(group.max())+1):
        members = np.flatnonzero(group == k)
        for j in range(0,len(members),60):
            rows.append((k, members[j:j+60]))
    step = max(19, max(g.shape[1] for g in glyphs)+2)
    height = max(26, max(g.shape[0] for g in glyphs)+2)
    canvas = Image.new('L', (60*step+40, len(rows)*height), 255)
    draw = ImageDraw.Draw(canvas)
    for line, (k, members) in enumerate(rows):
        draw.text((1, line*height+4), str(k), fill=0)
        for j, idx in enumerate(members):
            canvas.paste(Image.fromarray(glyphs[idx]), (35+j*step, line*height))
    canvas.save(path)
    return group.tolist(), sha256(path.read_bytes()).hexdigest()


def _region(page, number, ident, box, folder):
    x, y, r, t = box
    w, h = page.get_size()
    if page.get_rotation() or min(x, y, w-r, h-t) < 0:
        raise ValueError('unsupported image transform')
    if (r-x)*(t-y)*25 > 32_000_000:
        raise ValueError('image exceeds render budget')
    bmp = page.render(scale=5, crop=(x,y,w-r,h-t), grayscale=True)
    try:
        im = bmp.to_numpy().reshape(bmp.height, bmp.width).copy()
    finally:
        bmp.close()
    Image.fromarray(im).save(folder/f'{ident}.png')
    ink = im < 180
    xs, ys = _edges(ink, 0), _edges(ink, 1)
    split, parents = _header(ink, xs, ys[1])
    threshold, parts = _segment(im, xs, ys)
    groups, digest = _atlas(im, parts, folder/f'{ident}-digits.png')
    return dict(id=ident, page=number, bbox=[x,h-t,r,h-y], xs=xs, ys=ys, split=split, parents=parents,
                width=im.shape[1], height=im.shape[0], threshold=threshold, cells=parts,
                groups=groups, atlas_sha256=digest, pixels_sha256=sha256(im.tobytes()).hexdigest())


def prepare(data, folder):
    folder.mkdir(exist_ok=False, parents=True)
    result = dict(schema='picture-source-v1', source_sha256=sha256(data).hexdigest(),
                  pages=[], regions=[], issues=[])
    doc = pdf.PdfDocument(data)
    try:
        for n,page in enumerate(doc, 1):
            try:
                text = page.get_textpage()
                try:
                    lines = text.get_text_range().splitlines()
                finally:
                    text.close()
                result['pages'].append([s for s in lines if s.strip()])
                for j,obj in enumerate(page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE])):
                    box = obj.get_bounds()
                    if abs((box[2]-box[0])*(box[3]-box[1])) < .03*page.get_width()*page.get_height():
                        continue
                    ident = f'p{n}-{j}'
                    try:
                        result['regions'].append(_region(page, n, ident, box, folder))
                    except ValueError as exc:
                        result['issues'].append([ident, str(exc)])
            finally:
                page.close()
    finally:
        doc.close()
    if not result['regions']:
        result['issues'].append(['no_image_grid'])
    return result


def freeze(source, reviews):
    """Bind reviewer assertions to pixels, glyphs and scenario text before scoring."""
    if source['schema'] != 'picture-source-v1' or not source['regions'] or source['issues']:
        raise ValueError('unresolved source coverage')
    if set(reviews) != {r['id'] for r in source['regions']}:
        raise ValueError('review scope mismatch')
    tables = []
    for region in source['regions']:
        review = reviews[region['id']]
        for key in ('pixels_sha256', 'atlas_sha256'):
            if review[key] != region[key]:
                raise ValueError('review targets another image')
        digits = review['digits']
        if not re.fullmatch('[0-9]+', digits) or len(digits) != max(region['groups'])+1:
            raise ValueError('unreviewed glyphs')
        if review.get('all_glyphs_checked') is not True:
            raise ValueError('each occurrence must be reviewed')
        strings, offset = [], 0
        for cell in region['cells']:
            text = ''.join(digits[g] for g in region['groups'][offset:offset+len(cell)])
            if not cell or len(cell) != len(text) or (len(text)>1 and text.startswith('0')):
                raise ValueError('ambiguous digit sequence')
            strings.append(text)
            offset += len(cell)
        cols = len(region['xs'])-1
        if len(strings) != (len(region['ys'])-2)*cols or offset != len(region['groups']):
            raise ValueError('incomplete grid')
        rows = [strings[i:i+cols] for i in range(0,len(strings),cols)]
        paths = review['paths']
        if (len(paths) != cols or paths[0] != ['保单年度'] or len({tuple(p) for p in paths}) != cols
                or any(not all(p) for p in paths)):
            raise ValueError('unresolved headers')
        for a,b in zip(region['parents'],region['parents'][1:]):
            if any(len(p) != (2 if b-a>1 else 1) or p[0] != paths[a][0] for p in paths[a:b]):
                raise ValueError('parent span conflicts with visual labels')
        years = [int(row[0]) for row in rows]
        if not years or years[0] != 1 or any(x >= y for x,y in zip(years, years[1:])):
            raise ValueError('annual axis needs review')
        page = review['context_page']
        if not 1 <= page <= region['page'] or region['page']-page > 1:
            raise ValueError('nonlocal scenario')
        anchor = review['anchor']
        raw = re.sub(r'\s+', '', ''.join(source['pages'][page-1]))
        if not anchor or raw.count(anchor) != 1:
            raise ValueError('scenario not located uniquely')
        case = review['case']
        if set(case) != {'age','sex','years','premium','insured','payout','unit'}:
            raise ValueError('incomplete scenario')
        if (case['sex'] not in ('男','女') or ('女士' if case['sex']=='女' else '先生') not in anchor
                or str(case['age'])+'周岁' not in anchor or '为自己投保' not in anchor
                or '交费期间为'+str(case['years'])+'年' not in anchor
                or '红利领取方式为'+case['payout'] not in anchor
                or '单位：'+case['unit'] not in anchor):
            raise ValueError('scenario evidence mismatch')
        for k, label in [('premium','年交保险费'), ('insured','基本保险金额')]:
            terms = re.findall(label+r'为?(\d+(?:\.\d+)?)(万?)元',anchor)
            if len(terms)!=1 or Decimal(terms[0][0])*(10000 if terms[0][1] else 1) != case[k]:
                raise ValueError('basis evidence mismatch')
        # These checks do not fill any cell or silently change any digit.
        annual = paths.index(['年交保险费'])
        total = paths.index(['累计保险费'])
        for year, row in zip(years, rows):
            if (int(row[annual]) != (case['premium'] if year <= case['years'] else 0)
                    or int(row[total]) != case['premium']*min(year,case['years'])):
                raise ValueError('payment schedule needs manual review')
        tables.append(dict(**region, paths=paths, rows=rows, case=case, context_page=page, anchor=anchor))
    return dict(schema='picture-witness-v1', source_sha256=source['source_sha256'],
                page_count=len(source['pages']), tables=tables)
