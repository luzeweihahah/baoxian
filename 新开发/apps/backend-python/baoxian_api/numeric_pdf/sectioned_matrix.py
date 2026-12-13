"""Read age-by-year sections with geometrically owned condition notes."""

from bisect import bisect_right
from dataclasses import dataclass, field
import re
from statistics import median
from unicodedata import normalize

from .table_evidence import word_rows
from .tables import GlyphIndex, NUMERIC, make_table
from .text_geometry import text_tolerances

_YEAR_HEAD = re.compile(r'保单年度(?:末)?(?:[/\\]投保年龄)?|policyyear(?:[/\\]age)?', re.I)
_SEX = re.compile(r'[男女](?:性)?|male|female', re.I)
_PAYMENT = re.compile(r'趸[交缴]|一次性支付|一次交清|[一二三四五六七八九十\d]+年[交缴]|\d+|singlepay', re.I)
_TERM = re.compile(r'终身|至\d+(?:周)?岁|\d+(?:年)?|lifetime', re.I)
_ANNIVERSARY = re.compile(r'(首|第(\d+))个保单周年日起领')
_START_AGE = re.compile(r'\d+(?:周?岁)?|(?:首|第\d+)个保单周年日起领')
_LABELS = {
    'term': (re.compile(r'保险期间|保障期间|policyterm', re.I), _TERM),
    'payment': (re.compile(r'(?:交费|缴费)(?:期间|方式|期)|paymentterm', re.I), _PAYMENT),
    'sex': (re.compile(r'(?:被保险人)?性别|sex', re.I), _SEX),
    'start_age': (re.compile(r'(?:养老年金)?(?:领取起始|起领)年龄', re.I), _START_AGE),
}


def _clean(text):
    return re.sub(r'[\s:：]+', '', normalize('NFKC', text))


def _box(row):
    return [min(w['x0'] for w in row), min(w['top'] for w in row),
            max(w['x1'] for w in row), max(w['bottom'] for w in row)]


def _center(word):
    return (word['x0']+word['x1'])/2


def _age_header(row):
    if len(row) < 3 or not _YEAR_HEAD.fullmatch(_clean(row[0]['text'])):
        return None
    ages = [_clean(word['text']) for word in row[1:]]
    if not all(age.isdigit() and 0 <= int(age) <= 120 for age in ages):
        return None
    values = list(map(int, ages))
    if any(b <= a for a, b in zip(values, values[1:])):
        return None
    centers = [_center(w) for w in row[1:]]
    if any(b-a < 2 for a,b in zip(centers, centers[1:])):
        return None
    spacing = median(b-a for a,b in zip(centers, centers[1:]))
    first_data_edge = min((centers[0]+centers[1])/2-spacing, centers[0]-1)
    # To guard long combined year/age labels, the body row axis is checked
    # independently against the left edge of the first data column.
    edges = [min(first_data_edge, row[0]['x0'])-1, first_data_edge,
             *((a+b)/2 for a,b in zip(centers, centers[1:])), centers[-1]+spacing/2]
    if edges[0] >= edges[1]:
        return None
    return values, edges


def _read_note(row, left, width, page):
    box = _box(row)
    if box[0] < left - 6 or box[0] > left + max(16, width*.04) or box[2]-box[0] > max(120, width*.3):
        return None
    return _note_text(' '.join(w['text'] for w in row), box, page)


def _note_text(raw, box, page):
    fields = _clean(raw)
    for role, (label, value) in _LABELS.items():
        prefix = label.match(fields)
        if prefix:
            observed = fields[prefix.end():]
            return role, observed if value.fullmatch(observed) else None, raw, box, page
    if _SEX.fullmatch(fields):
        return 'sex', fields, raw, box, page
    if _PAYMENT.fullmatch(fields) and not fields.isdigit():
        return 'payment', fields, raw, box, page
    return None


def _scope(notes, previous):
    local = {}
    for role, value, raw, box, page in notes:
        if role in local and local[role]['value'] != value:
            return None
        local[role] = {'value': value, 'text': raw, 'bbox': box, 'page': page}
        if role == 'start_age' and value and (anniversary := _ANNIVERSARY.fullmatch(value)):
            local[role]['policy_anniversary'] = int(anniversary[2] or 1)
    if any(item['value'] is None for item in local.values()):
        return None
    # A sex-only heading belongs to the next matrix. Its payment belongs to
    # the explicitly established group above it, never to a heading below it.
    if local.keys() == {'sex'} and previous and previous.get('payment'):
        return {**previous, **local}
    if not {'sex', 'payment'} <= local.keys():
        return None
    return local


def _data_row(row, section, year):
    if len(row) < 2 or _clean(row[0]['text']) != str(year):
        return None
    edges = section.edges
    if not edges[0]-4 <= _center(row[0]) < edges[1]+1:
        return None
    values = {}
    for word in row[1:]:
        text = _clean(word['text'])
        column = bisect_right(edges, _center(word))-1
        if column < 1 or column >= len(edges)-1 or column in values:
            return None
        if not NUMERIC.fullmatch(text) and text not in ('-', '—', '–', '－'):
            return None
        values[column] = word['text']
    return values


@dataclass
class Section:
    ages: list
    edges: list
    evidence: dict
    header: list | None
    parent: str | None
    records: list = field(default_factory=list)
    last_year: int = 0

    def table(self, page, matrix, key, ordinal):
        rows = []
        if self.header:
            rows.append((self.header, {i: word['text'] for i, word in enumerate(self.header)}))
        rows.extend(self.records)
        bounds = [_box(row) for row,_ in rows]
        ys = [bounds[0][1], *((a[3]+b[1])/2 for a,b in zip(bounds,bounds[1:])), bounds[-1][3]]
        cells = [{'bbox':[self.edges[i],ys[r],self.edges[i+1],ys[r+1]], 'text': values.get(i,'')}
                 for r,(_,values) in enumerate(rows) for i in range(len(self.ages)+1)]
        table = make_table([self.edges[0],ys[0],self.edges[-1],ys[-1]], cells, page.page_number,
                           matrix, key, ordinal, 'native_age_year_section')
        if not self.header:
            table['header_rows_candidate'] = []
        table['continuation_of'] = self.parent
        table['section_scope'] = self.evidence
        table['age_axis'] = self.ages
        return table


def read_sectioned_matrices(page, transform, key, previous):
    """Return a fully evidenced page or leave it to the ordinary layout path."""
    xt, yt = text_tolerances(page)
    rows = word_rows(page.extract_words(x_tolerance=xt, y_tolerance=yt))
    headings = {i: header for i,row in enumerate(rows) if (header := _age_header(row))}
    if not headings and not previous:
        return [], None
    sections = []
    active = None
    previous_scope = previous[1].evidence if previous else None
    last_data = -1
    for i, row in enumerate(rows):
        if i in headings:
            ages, edges = headings[i]
            header_top = _box(row)[1]
            notes = [note for line in rows[last_data+1:i]
                     if header_top - _box(line)[3] <= 42
                     and (note := _read_note(line, edges[0], edges[-1]-edges[0], page.page_number))]
            first_in_lane = previous and last_data == -1 and header_top-page.bbox[1] <= 42
            if first_in_lane:
                pending = previous[2]
                if pending and all(abs(note[3][0]-edges[0]) < 16 for note in pending):
                    notes = [*pending, *notes]
            scope = _scope(notes, previous_scope)
            parent_id = None
            last_year = 0
            if scope is None and first_in_lane and not notes:
                parent_id, parent, pending = previous
                if (not pending and abs(edges[0]-parent.edges[0]) < 12
                        and set(ages) <= set(parent.ages)
                        and i+1 < len(rows) and rows[i+1][0]['text'] == str(parent.last_year+1)):
                    scope, last_year = parent.evidence, parent.last_year
            if scope is None:
                return [], None
            active = Section(ages, edges, scope, row, parent_id, last_year=last_year)
            sections.append(active)
            previous_scope = scope
            last_data = i
            continue
        if not row[0]['text'].isdigit() or len(row) < 2:
            continue
        if active is None and previous and i < min(headings, default=len(rows)):
            parent_id, parent, pending = previous
            if pending:
                return [], None
            if _box(row)[1]-page.bbox[1] > max(90, page.height*.2):
                return [], None
            active = Section(parent.ages, parent.edges, parent.evidence, None, parent_id,
                             last_year=parent.last_year)
            sections.append(active)
        if active is None:
            continue
        values = _data_row(row, active, active.last_year+1)
        if values is None:
            # A dense numeric line could be a lost data row, so reject the page.
            if all(NUMERIC.fullmatch(_clean(w['text'])) for w in row[1:]):
                return [], None
            continue
        active.last_year += 1
        active.records.append((row, {0:row[0]['text'], **values}))
        last_data = i
    # A bottom-of-page heading can establish a dated continuation before any
    # body row fits. Interior headings still require observed data.
    if not sections or any(not s.records for s in sections[:-1]) or (not sections[-1].records
            and (not sections[-1].header or _box(sections[-1].header)[1] < page.bbox[3] - 30)):
        return [], None
    tables = [s.table(page, transform, key, i) for i,s in enumerate(sections)]
    last = sections[-1]
    pending = [note for line in rows[last_data+1:] if page.bbox[3] - _box(line)[3] <= 30
               and (note := _read_note(line, last.edges[0], last.edges[-1]-last.edges[0], page.page_number))]
    return tables, (tables[-1]['table_id'], last, pending)


def _row_axis_text(table, rows):
    return {cell['row_index']: _clean(cell['raw_text']) for cell in table.get('cells', [])
            if cell['column_index'] == 0 and cell['row_index'] in rows}


def read_side_matrix_conditions(page, tables):
    """Use aligned native label/value rows beside an explicit age matrix."""
    glyphs = None
    for table in tables:
        xs, ys = table.get('column_edges_native', []), table.get('row_edges_native', [])
        if 'section_scope' in table or len(xs) < 4 or len(ys) < 4:
            continue
        header = sorted((c for c in table.get('cells', []) if c['row_index'] == 0),
                        key=lambda c: c['column_index'])
        if (len(header) != table['column_count'] or not _YEAR_HEAD.fullmatch(_clean(header[0]['raw_text']))
                or _row_axis_text(table, (1, 2)) != {1: '1', 2: '2'}):
            continue
        labels = [_clean(c['raw_text']) for c in header[1:]]
        if not all(label.isdigit() for label in labels):
            continue
        ages = [int(label) for label in labels]
        if ages[-1] > 120 or any(a >= b for a, b in zip(ages, ages[1:])):
            continue
        if glyphs is None:
            glyphs = GlyphIndex(page.chars)
        width = max(20, min(120, (xs[1] - xs[0]) * 1.5, (xs[-1] - xs[0]) * .8))
        choices = []
        for a, b in ((max(page.bbox[0], xs[0] - width), xs[0]),
                     (xs[-1], min(page.bbox[2], xs[-1] + width))):
            if a >= b:
                continue
            start = ys[0]
            end = ys[min(5, len(ys)-1)]
            if any(other is not table and other.get('cells') and (bounds := other['native_bounding_box'])
                   and min(b, bounds[2]) > max(a, bounds[0]) and min(end, bounds[3]) > max(start, bounds[1])
                   for other in tables):
                continue
            notes = []
            for y0, y1 in zip(ys[:5], ys[1:6]):
                row = [char for char in glyphs.within([a, y0, b, y1]) if char['text'].strip()]
                if row and (note := _note_text(''.join(c['text'] for c in sorted(row, key=lambda c: c['x0'])),
                                               _box(row), page.page_number)):
                    notes.append(note)
            if scope := _scope(notes, None):
                choices.append(scope)
        if len(choices) == 1:
            table['section_scope'] = choices[0]
            table['age_axis'] = ages


def inherit_section_conditions(tables):
    """Keep a headerless continuation body after the linker proves the alignment."""
    by_id = {table['table_id']: table for table in tables}
    for child in sorted(tables, key=lambda table: table['page_number']):
        parent = by_id.get(child.get('continuation_of'))
        if ('section_scope' in child or not parent or 'section_scope' not in parent
                or child['column_count'] != len(parent['age_axis']) + 1
                or 'ocr_min_confidence' in child):
            continue
        last = parent['row_count'] - 1
        year = _row_axis_text(parent, (last,)).get(last, '')
        if not year.isdigit():
            continue
        first = int(year) + 1
        expected = {0: str(first), 1: str(first + 1)} if child['row_count'] > 1 else {0: str(first)}
        if _row_axis_text(child, expected) != expected:
            continue
        child['section_scope'] = parent['section_scope']
        child['age_axis'] = parent['age_axis']
        child['header_rows_candidate'] = []
