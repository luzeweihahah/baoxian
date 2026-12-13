"""Identify diagonal watermark runs without discarding rotated business labels."""

from math import atan2, cos, degrees, hypot, sin
import re
from unicodedata import normalize


_LABEL = re.compile(
    r'(?:中国保险行业协会(?:仅供(?:参考|查阅|查询)(?:使用)?)?|仅供(?:演示|参考|查阅|查询|预览)(?:使用)?|'
    r'sample|watermark|for(?:reference|preview)only)(?:[0-9]{4})?', re.I,
)


def watermark_label(text):
    return bool(_LABEL.fullmatch(''.join(normalize('NFKC', text).split())))


def diagonal(dx, dy):
    if not dx or not dy:
        return False
    angle = abs(degrees(atan2(dy, dx))) % 180
    return 12 <= min(angle, 180 - angle) <= 78


def _diagonal_runs(chars):
    run = []
    for char in chars:
        matrix = char.get('matrix')
        if not matrix or not diagonal(*matrix[:2]):
            if run:
                yield run
                run = []
            continue
        if run:
            previous = run[-1]
            pa, pb, _, _, px, py = previous['matrix']
            a, b, _, _, x, y = matrix
            angle = atan2(pb, pa)
            dx, dy = x - px, y - py
            forward = dx * cos(angle) + dy * sin(angle)
            offset = dx * sin(angle) - dy * cos(angle)
            extent = max(previous['x1'] - previous['x0'], previous['bottom'] - previous['top'])
            if (previous.get('fontname') != char.get('fontname')
                    or hypot(a - pa, b - pb) > hypot(pa, pb) * .05
                    or not 0 <= forward <= extent * 2
                    or abs(offset) > extent * .12):
                yield run
                run = []
        run.append(char)
    if run:
        yield run


def native_watermarks(page, tables):
    """Return glyph identities to exclude, with the evidence for every candidate."""
    if not tables:
        return set(), []
    excluded, evidence = set(), []
    for run in _diagonal_runs(page.chars):
        text = ''.join(char['text'] for char in run).strip()
        if len(text) < 4:
            continue
        centers = [((c['x0'] + c['x1']) / 2, (c['top'] + c['bottom']) / 2) for c in run]
        crosses_table = False
        for table in tables:
            positions = {
                (cell['row_index'], cell['column_index'])
                for cell in table.get('cells', [])
                if cell['row_index'] > 0
                and any(cell['native_bounding_box'][0] <= x < cell['native_bounding_box'][2]
                        and cell['native_bounding_box'][1] <= y < cell['native_bounding_box'][3]
                        for x, y in centers)
            }
            if len({row for row, _ in positions}) >= 2 and len({col for _, col in positions}) >= 2:
                crosses_table = True
                break
        if not crosses_table:
            continue
        matched = watermark_label(text)
        if matched:
            excluded.update(id(c) for c in run)
        evidence.append({
            'source': 'native', 'status': 'filtered' if matched else 'needs_review', 'text': text,
            'bbox': [min(c['x0'] for c in run), min(c['top'] for c in run),
                     max(c['x1'] for c in run), max(c['bottom'] for c in run)],
            'glyph_count': len(run),
        })
    return excluded, evidence
