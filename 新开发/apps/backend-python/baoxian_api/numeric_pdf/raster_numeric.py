"""Attach raster recognition and review evidence to compact numeric pages."""
import re

from pdfplumber.utils import extract_text

from .ocr import recognize_page
from .tables import NUMERIC, GlyphIndex, extract_raster_tables
from .text_geometry import text_tolerances
from .watermarks import diagonal, watermark_label


def _overlaps(a, b):
    return min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])


def _fill_native_cells(page, tables):
    glyphs = GlyphIndex(page.chars)
    x_tolerance, y_tolerance = text_tolerances(page)
    for table in tables:
        for cell in table['cells']:
            characters = glyphs.within(cell['native_bounding_box'])
            if characters and not cell['raw_text']:
                cell['raw_text'] = extract_text(characters, x_tolerance=x_tolerance, y_tolerance=y_tolerance)
                cell['source_method'] = 'native'


def _fill_from_ocr(native_tables, blocks):
    for table in native_tables:
        changed = False
        for cell in table['cells']:
            if cell['raw_text']:
                cell['source_method'] = 'native'
                continue
            left, top, right, bottom = cell['native_bounding_box']
            selected = [block for block in blocks if
                        left <= block['native_bounding_box'][0] < block['native_bounding_box'][2] <= right
                        and top <= block['native_bounding_box'][1] < block['native_bounding_box'][3] <= bottom]
            if selected:
                selected.sort(key=lambda block: (block['native_bounding_box'][1], block['native_bounding_box'][0]))
                cell.update(raw_text='\n'.join(block['raw_text'] for block in selected),
                            extraction_confidence=min(block['extraction_confidence'] for block in selected),
                            source_block_ids=[block['block_id'] for block in selected])
                changed = True
        if changed:
            table['review_reasons'].append('ocr_numeric_values_not_verified')
            yield table


def _ocr_error(info, error, *, status='needs_ocr', default='ocr_failed'):
    code = str(error).partition(':')[0]
    if not code.startswith(('ocr_dependency_', 'ocr_model_', 'ocr_render_')):
        code = default
    info['review_reasons'].append(code)
    info['status'] = status
    info['ocr'].update(status='failed', error=code, detail=str(error))


def _watermark_blocks(blocks):
    result = []
    for block in blocks:
        points = block['original_reference']['render_polygon']
        (x0, y0), (x1, y1) = points[:2]
        if diagonal(x1 - x0, y1 - y0) and watermark_label(block['raw_text']):
            result.append(block)
    return result


def _withhold_intersecting_ocr_cells(tables, watermarks, page, rendered):
    import cv2
    import numpy as np

    scale_x, scale_y = rendered.width / page.width, rendered.height / page.height
    left, top = page.bbox[:2]
    for block in watermarks:
        polygon = np.array(block['original_reference']['render_polygon'], dtype=np.float32)
        for table in tables:
            if not _overlaps(table['native_bounding_box'], block['native_bounding_box']):
                continue
            for cell in table['cells']:
                box = cell['native_bounding_box']
                if cell.get('source_method') == 'native' or not _overlaps(box, block['native_bounding_box']):
                    continue
                x0, y0, x1, y1 = ((box[0] - left) * scale_x, (box[1] - top) * scale_y,
                                  (box[2] - left) * scale_x, (box[3] - top) * scale_y)
                rectangle = np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], dtype=np.float32)
                if cv2.intersectConvexConvex(polygon, rectangle)[0] > 0:
                    cell['raw_text'] = ''


def recognize_numeric_page(raw_page, page, info, config, parse_key, native_tables):
    reasons = info['review_reasons']
    info.update(route='ocr_with_native' if page.chars else 'ocr', ocr={})
    try:
        blocks, rendered, details = recognize_page(raw_page, page, info, config, parse_key)
    except Exception as error:
        _ocr_error(info, error)
        return []

    info['ocr'] = {**details, 'status': 'completed', 'blocks': blocks}
    if not blocks:
        # Native/OCR overlap filtering can consume all detections on a mixed page.
        # A retained native table still supplies structure in that case.
        reasons.append('ocr_no_additional_text' if details['recognized_count'] else 'ocr_no_text_detected')
        info['status'] = 'completed_with_warnings' if native_tables else 'needs_ocr'
        return []
    reasons.append('ocr_numeric_values_not_verified')
    if any(block['extraction_confidence'] < config.ocr_min_confidence for block in blocks):
        reasons.append('ocr_low_confidence')
    watermarks = _watermark_blocks(blocks)
    if watermarks:
        info.setdefault('watermarks', []).extend(
            {'source': 'ocr', 'status': 'needs_review', 'text': block['raw_text'],
             'bbox': block['native_bounding_box'], 'block_id': block['block_id']}
            for block in watermarks
        )
        watermark_ids = {block['block_id'] for block in watermarks}
        blocks = [block for block in blocks if block['block_id'] not in watermark_ids]
    try:
        raster_tables = extract_raster_tables(rendered, blocks, page, info['native_to_standard'], parse_key)
    except Exception as error:
        _ocr_error(info, error, status='needs_review', default='ocr_grid_extraction_failed')
        return []

    raster_tables = [table for table in raster_tables if not any(
        _overlaps(table['native_bounding_box'], native['native_bounding_box']) for native in native_tables
    )]
    if page.chars and info['suspicious_char_ratio'] <= config.suspicious_char_ratio:
        _fill_native_cells(page, raster_tables)
    raster_tables = [table for table in raster_tables if any(cell['raw_text'].strip() for cell in table['cells'])]
    assisted = list(_fill_from_ocr(native_tables, blocks))
    if watermarks:
        _withhold_intersecting_ocr_cells([*raster_tables, *assisted], watermarks, page, rendered)
    if not raster_tables and (not native_tables or any(
        NUMERIC.fullmatch(block['raw_text'].strip()) and not any(
            _overlaps(block['native_bounding_box'], table['native_bounding_box']) for table in native_tables
        ) for block in blocks
    )):
        reasons.append('ocr_grid_missing')
        info['status'] = 'needs_review'
    else:
        info['status'] = 'completed_with_warnings'

    for table in [*raster_tables, *assisted]:
        table['ocr_min_confidence'] = config.ocr_min_confidence
        if any(not cell['raw_text'] for cell in table['cells']):
            reasons.append('ocr_unobserved_cells')
        box = table['native_bounding_box']
        table.setdefault('context_candidates', []).extend(
            {'raw_text': block['raw_text'], 'native_bounding_box': b, 'position': 'above'}
            for block in blocks if (b := block['native_bounding_box'])[3] <= box[1]
            and min(b[2], box[2]) > max(b[0], box[0])
        )
        first = next((cell for cell in table['cells'] if cell['row_index'] == 0 and cell['column_index'] == 0), {})
        if re.fullmatch(r'\d+(?:\.\d+)?', first.get('raw_text', '').strip()):
            table['header_rows_candidate'] = []
    return raster_tables


def raster_table_evidence(table):
    cutoff = table['ocr_min_confidence']
    cells = []
    for cell in table['cells']:
        if not cell['raw_text']:
            continue
        confidence = cell.get('extraction_confidence')
        cells.append({'row': cell['row_index'], 'column': cell['column_index'],
                      'bbox': cell['native_bounding_box'], 'confidence': confidence,
                      'source_method': cell.get('source_method', 'ocr'),
                      'source_block_ids': cell.get('source_block_ids', []),
                      'low_confidence': confidence is not None and confidence < cutoff})
    return {'method': table['extraction_method'], 'review_reasons': sorted(set(table['review_reasons'])),
            'min_confidence': cutoff, 'observed_cells': cells}


def raster_context_lines(info, tables):
    for block in info['ocr'].get('blocks', []):
        box = block['native_bounding_box']
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if any(left <= x < right and top <= y < bottom
               for left, top, right, bottom in (table['native_bounding_box'] for table in tables)):
            continue
        if block['raw_text'].strip():
            yield {'text': block['raw_text'], 'page': info['page_number'], 'bbox': box,
                   'source_block_ids': [block['block_id']]}
