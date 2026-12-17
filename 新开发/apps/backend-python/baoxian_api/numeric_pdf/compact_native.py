"""Extract a compact numeric table input from native or raster PDF pages.

Cells are temporary recognition data, never part of the returned structure.
"""
from pathlib import Path
from hashlib import sha256
from io import BytesIO
from statistics import median
import re

import pdfplumber
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .common import file_hash
from .continuations import bind_continuations
from .layout import native_lines
from .models import ParseConfig
from .preflight import inspect_page
from .sectioned_matrix import inherit_section_conditions, read_sectioned_matrices, read_side_matrix_conditions
from .table_evidence import capture
from .tables import extract_native_tables, temporary_table_cells
from .watermarks import native_watermarks


def _grid(table):
    rows, cols = table['row_count'], table['column_count']
    result = [[None for _ in range(cols)] for _ in range(rows)]
    for cell in table.get('cells', []):
        row, col = cell['row_index'], cell['column_index']
        height, width = cell.get('row_span', 1), cell.get('column_span', 1)
        if min(row, col) < 0 or min(height, width) < 1 or row + height > rows or col + width > cols:
            raise ValueError('invalid_temporary_cell_span')
        if 'ocr_min_confidence' in table and not cell['raw_text']:
            # An OCR miss cannot establish a confirmed blank grid position.
            continue
        for r in range(row, row + height):
            for c in range(col, col + width):
                if result[r][c] is not None:
                    raise ValueError('overlapping_temporary_cells')
                result[r][c] = [cell['raw_text'], height, width] if (r, c) == (row, col) else -1
    if table.get('fill_empty_from_continuation_axis'):
        for row in result:
            for col, value in enumerate(row):
                if value is None:
                    row[col] = ['', 1, 1]
    return result


def _relations(line, tables, page=None):
    box = [line['x0'], line['top'], line['x1'], line['bottom']]
    if page is not None and re.search(r'保险期间|缴费|交费|性别|[男女]性|终身|趸交|\d+年交', line.get('text', '')):
        height = box[3] - box[1]
        beside = []
        for table in tables:
            if table['page_number'] != page or not table.get('cells'):
                continue
            left, top, right, bottom = table['native_bounding_box']
            gap = max(left - box[2], box[0] - right)
            if (0 <= gap <= max(12, 2*height) and box[3] > top and box[1] < bottom
                    and abs(box[1] - top) <= max(12, 4*height)):
                beside.append(table)
        if len(beside) == 1:
            return box, [{'table_id': beside[0]['table_id'], 'position': 'beside'}]
    compatible = [t for t in tables if min(box[2], t['native_bounding_box'][2]) >
                  max(box[0], t['native_bounding_box'][0])]
    before = [t for t in compatible if (page is not None and t['page_number'] < page) or
              (page is None or t['page_number'] == page) and t['native_bounding_box'][3] <= box[1] + .5]
    after = [t for t in compatible if (page is not None and t['page_number'] > page) or
             (page is None or t['page_number'] == page) and t['native_bounding_box'][1] >= box[3] - .5]
    previous = max(before, key=lambda t: (t.get('page_number', 1), t['native_bounding_box'][3]), default=None)
    following = min(after, key=lambda t: (t.get('page_number', 1), t['native_bounding_box'][1]), default=None)
    if previous and following and page is not None and previous['page_number'] != following['page_number']:
        candidates = following.get('continuation_candidates') or []
        unresolved = following.get('continuation_status') in ('ambiguous', 'unresolved')
        related = (following.get('continuation_of') == previous['table_id'] or
                   unresolved and (not candidates or previous['table_id'] in candidates))
        if not related:
            if previous['page_number'] != page:
                previous = None
            if following['page_number'] != page:
                following = None
    elif page is not None:
        if previous and previous['page_number'] != page:
            previous = None
        if following and following['page_number'] != page:
            following = None
    relations = []
    if previous:
        relations.append({'table_id': previous['table_id'], 'position': 'between_tables' if following else 'after'})
    if following:
        relations.append({'table_id': following['table_id'], 'position': 'between_tables' if previous else 'before'})
    return box, relations


def _fragment_text_line(line, tables):
    """Suppress only whole text lines already represented by fragment tokens."""
    text = ''.join(line['text'].split())
    for table in tables:
        if table.get('cells') or not table.get('tokens'):
            continue
        nearby = [token for token in table['tokens']
                  if min(line['x1'], token['native_bounding_box'][2]) > max(line['x0'], token['native_bounding_box'][0])
                  and min(line['bottom'], token['native_bounding_box'][3]) > max(line['top'], token['native_bounding_box'][1])]
        if nearby and ''.join(''.join(t['text'].split()) for t in sorted(nearby, key=lambda x: x['native_bounding_box'][0])) == text:
            return True
    return False


def _group_contexts(lines):
    groups = []
    for line in sorted(lines, key=lambda x: (x['page'], x['bbox'][1], x['bbox'][0])):
        selected = None
        for group in reversed(groups):
            if (group['page'] != line['page'] or group['relations'] != line['relations']
                    or ('source_block_ids' in group) != ('source_block_ids' in line)):
                continue
            last, box = group['_last'], line['bbox']
            height = median([last[3] - last[1], box[3] - box[1]])
            gap = box[1] - last[3]
            if (-.5 <= gap <= max(1, height) * 1.8 and
                    abs(box[0] - last[0]) <= max(1, height) * 1.5 and
                    min(box[2], last[2]) > max(box[0], last[0])):
                selected = group
                break
        if selected is None:
            groups.append({**line, '_last': line['bbox']})
        else:
            selected['text'] += '\n' + line['text']
            if 'source_block_ids' in line:
                selected['source_block_ids'] += line['source_block_ids']
            old, box = selected['bbox'], line['bbox']
            selected['bbox'] = [min(old[0], box[0]), min(old[1], box[1]),
                                max(old[2], box[2]), max(old[3], box[3])]
            selected['_last'] = box
    for group in groups:
        del group['_last']
    return groups


def _append_section_contexts(tables, contexts, opening):
    note_contexts = {}
    for table in tables:
        if 'section_scope' not in table:
            continue
        context_ids = []
        for role, note in table['section_scope'].items():
            key = (note['page'], tuple(note['bbox']), note['text'], role)
            if key not in note_contexts:
                first = opening is not None and (note['page'], note['bbox'][3]) <= opening
                note_contexts[key] = {
                    'context_id': f'c{len(contexts)+1}', 'page': note['page'], 'bbox': note['bbox'],
                    'text': note['text'], 'relations': [],
                    'document_position': 'opening' if first else 'body',
                }
                contexts.append(note_contexts[key])
            context = note_contexts[key]
            context['relations'].append({'table_id': table['table_id'], 'position': 'section_scope'})
            context_ids.append(context['context_id'])
        table['context_ids'] = context_ids


def serialize_grid(table):
    cells, tokens = table.get('cells', []), table.get('tokens', [])
    grid = _grid(table) if cells else []
    missing = any(slot is None for row in grid for slot in row)
    status = 'partial' if missing else 'complete' if cells else 'fragment'
    item = {'table_id': table['table_id'], 'page': table['page_number'],
            'bbox': table['native_bounding_box'], 'row_count': table['row_count'],
            'column_count': table['column_count'],
            'x_edges': table.get('column_edges_native', []),
            'y_edges': table.get('row_edges_native', []),
            'header_rows': table.get('header_rows_candidate', []),
            'continuation_of': table.get('continuation_of'),
            'structure_status': status, 'grid': grid}
    if table.get('fill_empty_from_continuation_axis'):
        occupied = sum(cell.get('row_span', 1) * cell.get('column_span', 1) for cell in cells)
        item['empty_cell_inference'] = {'method': 'inherited_continuation_axis',
                                        'count': table['row_count'] * table['column_count'] - occupied}
    if tokens and (not cells or table.get('structure_status') == 'recovered_continuation'):
        item['tokens'] = [{'text': t['text'], 'bbox': t['native_bounding_box'],
                           'row_index': t.get('row_index')} for t in tokens]
    if table.get('continuation_status') == 'ambiguous':
        item['continuation_status'] = 'ambiguous'
        item['continuation_candidates'] = table['continuation_candidates']
    if 'section_scope' in table:
        item['section_scope'] = table['section_scope']
        item['age_axis'] = table['age_axis']
        item['context_ids'] = table['context_ids']
    return item


def _table_geometry(tables):
    return [(table['row_edges_native'], table['column_edges_native']) for table in tables]


def _native_candidates(page, transform, digest, *, allow_section_scope, previous_section):
    if allow_section_scope:
        tables, next_section = read_sectioned_matrices(page, transform, digest, previous_section)
        if tables:
            return tables, [], next_section
    rejected = []
    tables = extract_native_tables(page, transform, digest, allow_borderless=True, rejected=rejected)
    return tables, rejected, None


def extract_mapping_input(source, document_version_id, document_type, *, config=None, expected_source_sha256=None):
    """Return compact PDF mapping input without database or cache side effects.

    layout_sha256 is null because there is no preceding layout file. The source
    hash is recorded separately and is never presented as a layout hash.
    """
    from .native import page_needs_ocr
    from .raster_numeric import raster_context_lines, raster_table_evidence, recognize_numeric_page

    if document_type not in ('premium_rate', 'cash_value'):
        raise ValueError('numeric_document_type_required')
    if not isinstance(source, bytes):
        source = Path(source)
    config = config or ParseConfig(extract_tables=True, ocr_mode='auto')
    if config.page_selection != 'all' or config.page_numbers:
        raise ValueError('compact_native_requires_all_pages')
    in_memory = isinstance(source, bytes)
    digest = sha256(source).hexdigest() if in_memory else file_hash(source)
    if expected_source_sha256 is not None and digest != expected_source_sha256:
        raise ValueError('file_hash_mismatch')
    repaired_xref = False
    try:
        reader = PdfReader(BytesIO(source) if in_memory else source, strict=True)
    except PdfReadError as error:
        if str(error) != 'Broken xref table':
            raise
        reader = PdfReader(BytesIO(source) if in_memory else source, strict=False)
        repaired_xref = True
    if reader.is_encrypted and not reader.decrypt(''):
        raise ValueError('encrypted_pdf_not_supported')
    if not reader.pages or len(reader.pages) > config.max_pages:
        raise ValueError('compact_native_page_count_invalid')
    pages, tables, lines = [], [], []
    previous_section = None
    with pdfplumber.open(BytesIO(source) if in_memory else source) as pdf:
        if len(pdf.pages) != len(reader.pages):
            raise ValueError('pdf_page_count_mismatch')
        for index, page in enumerate(pdf.pages):
            info = inspect_page(page, reader.pages[index], config)
            needs_ocr = config.ocr_mode == 'force' or page_needs_ocr(info, config)
            if needs_ocr and config.ocr_mode == 'off':
                raise ValueError('compact_native_page_needs_ocr')
            found = []
            table_page = page
            next_section = None
            if not needs_ocr or (config.ocr_mode != 'force' and info['content_type'] == 'mixed'
                                 and info['suspicious_char_ratio'] <= config.suspicious_char_ratio):
                with temporary_table_cells():
                    arguments = {'allow_section_scope': not needs_ocr and document_type == 'cash_value',
                                 'previous_section': previous_section}
                    found, rejected, next_section = _native_candidates(page, info['native_to_standard'],
                                                                       digest, **arguments)
                    excluded, watermarks = native_watermarks(page, found)
                    if excluded:
                        filtered = page.filter(lambda obj: id(obj) not in excluded)
                        cleaned, filtered_rejected, clean_section = _native_candidates(
                            filtered, info['native_to_standard'], digest, **arguments)
                        if _table_geometry(cleaned) == _table_geometry(found):
                            table_page, found, rejected = filtered, cleaned, filtered_rejected
                            next_section = clean_section
                        else:
                            for watermark in watermarks:
                                watermark['status'] = 'needs_review'
                    if watermarks:
                        info['watermarks'] = watermarks
                    if next_section is None:
                        found = capture(table_page, found, info['native_to_standard'], digest,
                                        rejected, compact=True)
                        if not needs_ocr and document_type == 'cash_value':
                            read_side_matrix_conditions(table_page, found)
            previous_section = next_section
            info['status'] = 'completed' if any(table.get('cells') for table in found) else 'needs_review'
            info['review_reasons'] = [r for r in info['review_reasons']
                                      if r not in ('ocr_not_implemented', 'layout_engine_not_implemented')]
            if needs_ocr:
                # Native fragments are preserved, but do not suppress a raster grid.
                grids = [t for t in found if t.get('cells')]
                raster = recognize_numeric_page(reader.pages[index], table_page, info, config, digest, grids)
                found.extend(raster)
                lines.extend(raster_context_lines(info, found))
            info['table_count'] = len(found)
            page_lines = native_lines(table_page, found)
            for line in page_lines:
                if line['text'].strip() and not _fragment_text_line(line, found):
                    box = [line['x0'], line['top'], line['x1'], line['bottom']]
                    lines.append({'text': line['text'], 'page': index + 1,
                                  'bbox': box})
            tables.extend(found)
            # Compact grids and contexts use native display coordinates.
            info['width'], info['height'] = page.width, page.height
            pages.append(info)
            page.close()
    layout = bind_continuations({'pages': pages, 'tables': tables}, temporary=True)
    inherit_section_conditions(layout['tables'])
    for line in lines:
        box = line['bbox']
        _, line['relations'] = _relations({'x0': box[0], 'top': box[1], 'x1': box[2], 'bottom': box[3],
                                          'text': line['text']},
                                         layout['tables'], page=line['page'])
    first = min(((t['page_number'], t['native_bounding_box'][1]) for t in layout['tables']), default=None)
    contexts = []
    for index, line in enumerate(_group_contexts(lines)):
        opening = first is not None and (line['page'], line['bbox'][3]) <= first
        contexts.append({'context_id': f'c{index + 1}', **line,
                         'document_position': 'opening' if opening else 'body'})
    _append_section_contexts(layout['tables'], contexts, first)
    output_tables = [serialize_grid(table) for table in layout['tables']]
    used_ocr = any('ocr' in page for page in pages)
    for table, output in zip(layout['tables'], output_tables):
        if 'ocr_min_confidence' in table:
            output['ocr_evidence'] = raster_table_evidence(table)
        if used_ocr and table.get('continuation_evidence'):
            output['continuation_evidence'] = table['continuation_evidence']
    output_pages = [{'page': p['page_number'], 'width': p['width'], 'height': p['height'],
                     'rotation': p['rotation']} for p in pages]
    for page, output in zip(pages, output_pages):
        if page.get('watermarks'):
            output['watermarks'] = page['watermarks']
            if any(mark['status'] == 'needs_review' for mark in page['watermarks']):
                page['review_reasons'].append('watermark_interference_needs_review')
                output['review_reasons'] = sorted(set(page['review_reasons']))
    result = {'schema': 'mapping-input-v1', 'document_version_id': document_version_id,
              'document_type': document_type, 'layout_sha256': None, 'source_sha256': digest,
              'pages': output_pages, 'contexts': contexts, 'tables': output_tables}
    if used_ocr:
        for page, output in zip(pages, output_pages):
            output.update(content_type=page['content_type'], route=page['route'], status=page['status'],
                          review_reasons=sorted(set(page['review_reasons'])), table_count=page['table_count'])
            if 'ocr' in page:
                output['ocr'] = page['ocr']
        unread = sum(page['status'] in ('needs_review', 'needs_ocr') for page in pages)
        has_grid = any(table['grid'] for table in output_tables)
        result['status'] = ('failed' if not has_grid else
                            'partial' if unread else 'completed_with_warnings')
    elif any('watermark_interference_needs_review' in p['review_reasons'] for p in pages):
        result['status'] = 'completed_with_warnings'
    if repaired_xref:
        for page in output_pages:
            page['status'] = 'needs_review'
            page['review_reasons'] = sorted(set(page.get('review_reasons', []) + ['pdf_xref_recovered']))
        result['status'] = 'partial'
    if not in_memory and file_hash(source) != digest:
        raise ValueError('input_changed_during_parse')
    return result
