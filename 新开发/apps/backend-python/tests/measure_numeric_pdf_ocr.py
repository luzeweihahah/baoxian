"""Score the four production PDF parsers over the fixed association OCR images."""
import argparse
from collections import defaultdict
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import runpy
from time import perf_counter
from unittest.mock import patch

from PIL import Image
import psutil
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from baoxian_api.documents import _parse_numeric_layout, _parse_text_layout
from baoxian_api.numeric_pdf import native, raster_numeric
from baoxian_api.numeric_pdf.ocr import recognize_page


EVAL = runpy.run_path(str(Path(__file__).resolve().parents[3] / 'scripts/association-ocr-eval.py'))


def image_pdf(entries, image_root, dpi):
    writer = PdfWriter()
    for entry in entries:
        path = image_root / entry['image']
        with Image.open(path) as source:
            image = source.convert('RGB')
        width, height = (pixels * 72 / dpi for pixels in image.size)
        page = writer.add_blank_page(width=width, height=height)
        raster = DecodedStreamObject()
        raster.set_data(image.tobytes())
        raster.update({NameObject(key): value for key, value in {
            '/Type': NameObject('/XObject'), '/Subtype': NameObject('/Image'),
            '/Width': NumberObject(image.width), '/Height': NumberObject(image.height),
            '/ColorSpace': NameObject('/DeviceRGB'), '/BitsPerComponent': NumberObject(8),
        }.items()})
        page[NameObject('/Resources')] = DictionaryObject({
            NameObject('/XObject'): DictionaryObject({
                NameObject('/PageImage'): writer._add_object(raster.flate_encode()),
            }),
        })
        content = DecodedStreamObject()
        content.set_data(f'q {width:.10f} 0 0 {height:.10f} 0 0 cm /PageImage Do Q\n'.encode('ascii'))
        page.replace_contents(content)
    result = BytesIO()
    writer.write(result)
    return result.getvalue()


def project_page(page, page_ids, entry, layout, numeric):
    number = page.get('page', page.get('page_number'))
    width, height = entry['size']

    def pixels(box):
        return [max(0, min(value * extent / page[dimension], extent))
                for value, extent, dimension in zip(box, (width, height) * 2, ('width', 'height') * 2)]

    def valid(box):
        return box[0] < box[2] and box[1] < box[3]

    source = (page.get('ocr', {}).get('blocks', []) if numeric else
              [block for block in layout['blocks'] if block['page_number'] == number
               and block['block_type'] == 'paragraph'])
    text = [{'text': block['raw_text'], 'bbox': pixels(block['native_bounding_box'])} for block in source]
    result = {'text_blocks': [block for block in text if valid(block['bbox'])], 'tables': [], 'cells': []}
    all_tables = {table['table_id']: table for table in layout['tables']}
    for table in all_tables.values():
        if table['page'] != number:
            continue
        bbox = pixels(table['bbox'])
        if not valid(bbox) or not table['row_count'] or not table['column_count']:
            continue
        table_id = table['table_id']
        parent = all_tables.get(table['continuation_of'])
        header = table['header_rows'] if table['grid'] else []
        candidate = {
            'table_id': table_id, 'bbox': bbox, 'rows': table['row_count'], 'columns': table['column_count'],
            'header_rows': header,
            'headers': [[slot[0] if isinstance(slot, list) else '' for slot in table['grid'][row]]
                        for row in header],
            'continuation_of': [page_ids[parent['page']], parent['table_id']] if parent else None,
            'merges': [],
        }
        result['tables'].append(candidate)
        evidence = {(cell['row'], cell['column']): cell
                    for cell in table.get('ocr_evidence', {}).get('observed_cells', [])}
        for row, slots in enumerate(table['grid']):
            for column, slot in enumerate(slots):
                if not isinstance(slot, list):
                    continue
                raw, rows, columns = slot
                if rows > 1 or columns > 1:
                    candidate['merges'].append([row, column, rows, columns])
                proof = evidence.get((row, column))
                xs, ys = table['x_edges'], table['y_edges']
                if proof:
                    cell_bbox = pixels(proof['bbox'])
                elif len(xs) > column + columns and len(ys) > row + rows:
                    cell_bbox = pixels([xs[column], ys[row], xs[column + columns], ys[row + rows]])
                else:
                    continue
                if valid(cell_bbox):
                    result['cells'].append({'table_id': table_id, 'row': row, 'column': column,
                                            'bbox': cell_bbox, 'raw': raw,
                                            'review_required': bool(proof and proof['low_confidence'])})
    return result


def measure(manifest_path, retained_root, directory):
    manifest = EVAL['load_manifest'](manifest_path)
    EVAL['verify_images'](manifest_path, retained_root)
    groups = defaultdict(list)
    for entry in manifest['pages']:
        groups[entry['document_id']].append(entry)
    directory.mkdir(parents=True, exist_ok=True)
    records, documents = [], []
    evidence = None
    process = psutil.Process()
    peak = 0
    for document in manifest['source_documents']:
        doc_id = document['document_id']
        entries = sorted(groups[doc_id], key=lambda entry: entry['source_page'])
        image_root = retained_root if document['group'] == 'retained' else manifest_path.parent
        body = image_pdf(entries, image_root, document.get('raster', {}).get('dpi', 180))
        digest = sha256(body).hexdigest()
        (directory / f'{doc_id}.pdf').write_bytes(body)
        numeric = document['document_type'] in ('premium_rate', 'cash_value')
        parser = _parse_numeric_layout if numeric else _parse_text_layout
        ocr_timings = {}

        def timed_recognition(raw_page, page, *args):
            nonlocal peak
            started = perf_counter()
            try:
                return recognize_page(raw_page, page, *args)
            finally:
                memory = process.memory_info()
                peak = max(peak, getattr(memory, 'peak_wset', memory.rss))
                ocr_timings[page.page_number] = ((perf_counter() - started) * 1000, peak)

        started = perf_counter()
        with patch.object(raster_numeric if numeric else native, 'recognize_page', timed_recognition):
            layout = parser(body, doc_id, document['document_type'], digest)
        duration = (perf_counter() - started) * 1000
        assert layout['source_sha256'] == digest
        assert len(layout['pages']) == len(entries)
        (directory / f'{doc_id}.layout.json').write_text(
            json.dumps(layout, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        documents.append({'document_id': doc_id, 'schema': layout['schema'], 'source_sha256': digest,
                          'status': layout['status'], 'elapsed_ms': duration,
                          'recorded_pages': len(entries), 'original_pages': document['original_page_count'],
                          'tables': len(layout['tables']), 'chunks': len(layout.get('chunks', []))})
        page_ids = {number: entry['page_id'] for number, entry in enumerate(entries, 1)}
        for index, (entry, page) in enumerate(zip(entries, layout['pages'], strict=True), 1):
            ocr = page.get('ocr', {})
            evidence = ocr.get('engine_evidence', evidence)
            reasons = page['review_reasons']
            record = {'page_id': entry['page_id'], 'image_sha256': entry['image_sha256'],
                      'review_required': bool(reasons), 'phase': 'warm' if records else 'cold'}
            if index in ocr_timings:
                record['elapsed_ms'], record['peak_rss_bytes'] = ocr_timings[index]
            if ocr.get('status') == 'failed':
                error = ocr.get('error', 'ocr_failed')
                status = 'engine_unavailable' if error.startswith(('ocr_model_', 'ocr_dependency_')) else 'error'
                record.update(status=status, error=error)
            elif page['status'] in ('needs_ocr', 'failed'):
                record.update(status='unreadable', error=', '.join(reasons))
            else:
                result = project_page(page, page_ids, entry, layout, numeric)
                partial = page['status'] == 'needs_review' or numeric and any(
                    table['structure_status'] != 'complete' for table in layout['tables'] if table['page'] == index)
                record.update(status='partial' if partial else 'ok', result=result)
                if partial:
                    record['error'] = ', '.join(reasons) or 'incomplete grid'
            records.append(record)
            print(f'{record["page_id"]} {record["status"]} {len(record.get("result", {}).get("tables", []))} tables', flush=True)
    return {'schema': 'association-ocr-run-v1', 'run_id': 'rapidocr-cpu-parser', 'kind': 'measurement',
            'track': 'end_to_end', 'manifest_sha256': EVAL['sha256'](manifest_path), 'engine': evidence or {
                'name': 'rapidocr', 'version': None, 'model': None, 'device': 'cpu', 'weights': {}},
            'pages': records, 'documents': documents, 'timing_scope': 'OCR wall time per page, parser wall time per document'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, default=EVAL['FIXTURES'] / 'manifest.json')
    parser.add_argument('--retained-root', type=Path, required=True)
    parser.add_argument('--out-dir', type=Path, required=True)
    args = parser.parse_args()
    run = measure(args.manifest, args.retained_root, args.out_dir)
    (args.out_dir / 'parser-run.json').write_text(
        json.dumps(run, ensure_ascii=False, allow_nan=False, indent=2) + '\n', encoding='utf-8')
