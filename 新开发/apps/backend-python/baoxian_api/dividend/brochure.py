"""Read reviewed PDF scenarios using hash-bound page, table and column evidence."""

from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
import unicodedata

import pdfplumber

from ..association_detail import normalize_filing_number
from ..conversation_materials import document_reference


EVIDENCE = json.loads(Path(__file__).with_name('evidence.json').read_text(encoding='utf-8'))
BROCHURES = {evidence['sha256']: evidence for evidence in EVIDENCE['brochures']}


def compact(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text))


def filing_key(value):
    return normalize_filing_number(value) or compact(value or '')


def checked_text(pdf, location):
    page = pdf.pages[location['page'] - 1]
    text = (page.crop(location['bbox']) if 'bbox' in location else page).extract_text() or ''
    plain = compact(text)
    if any(compact(expected) not in plain for expected in location['contains']):
        raise ValueError(f'brochure_text_evidence_mismatch_page_{location["page"]}')
    return {'page': location['page'], 'bbox': location.get('bbox'), 'verified_phrases': location['contains']}


def table_at(pdf, location):
    page = pdf.pages[location['page'] - 1]
    choices = [table for table in page.find_tables() if abs(table.bbox[1] - location['top']) <= 1
               and max(len(row.cells) for row in table.rows) == location['columns']]
    if len(choices) != 1:
        raise ValueError(f'brochure_table_not_unique_page_{location["page"]}')
    return choices[0]


def cell_widths(table, row_index):
    row = table.rows[row_index]
    if any(cell is None for cell in row.cells):
        raise ValueError('brochure_unresolved_data_columns')
    return [(cell[0], cell[2]) for cell in row.cells]


def match_headers(table, rows, case, location):
    results = []
    for field in case['fields']:
        column = field['column']
        data_cell = table.rows[location['headers']].cells[column]
        header = []
        for row_index, header_column, label in field['headers']:
            raw = rows[row_index][header_column]
            bbox = table.rows[row_index].cells[header_column]
            if (raw is None or compact(raw) != compact(label) or bbox is None or data_cell is None
                    or bbox[0] > data_cell[0] + 1 or bbox[2] < data_cell[2] - 1):
                raise ValueError(f'brochure_header_evidence_mismatch_{field["key"]}')
            header.append({'page': location['page'], 'bbox': bbox, 'raw': raw})
        results.append((field, header))
    return results


def parse_axes(row, case):
    key = compact(row[case['year_column']] or '')
    year = re.fullmatch(r'([1-9]\d{0,2})/(\d{1,3})' if case['year_match'] == 'year_age' else r'([1-9]\d{0,2})',
                        key)
    if not year:
        raise ValueError('brochure_unrecognized_policy_year')
    year_number = int(year[1])
    age = int(year[2]) if case['year_match'] == 'year_age' else int(row[case['age_column']])
    if age != case['inputs']['age'] + year_number:
        raise ValueError('brochure_policy_year_age_mismatch')
    premium = case['inputs']['premium_amount'] if year_number <= case['inputs']['payment_term_years'] else '0'
    actual = read_amount(row[case['annual_premium_column']])
    if actual['value'] is None or Decimal(actual['value']) != Decimal(premium):
        raise ValueError('brochure_premium_basis_mismatch')
    return year_number, age


def read_amount(raw):
    value = compact(raw or '')
    if value in ('', '-', '—', '--'):
        return {'status': 'missing', 'value': None, 'printed': raw}
    if re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?', value):
        return {'status': 'printed', 'value': str(Decimal(value.replace(',', ''))), 'printed': raw}
    return {'status': 'unrecognized', 'value': None, 'printed': raw}


def printed_rows(pdf, case, method):
    rows_by_year = {}
    anchor, headers = None, None
    for location in case['tables']:
        table = table_at(pdf, location)
        rows = table.extract()
        if location['headers']:
            headers = match_headers(table, rows, case, location)
            anchor = cell_widths(table, location['headers'])
        else:
            widths = cell_widths(table, 0)
            if anchor is None or len(anchor) != len(widths) or any(
                abs(left - x) > 1 or abs(right - y) > 1
                for (left, right), (x, y) in zip(anchor, widths)
            ):
                raise ValueError('brochure_continuation_columns_mismatch')
        for index in range(location['headers'], len(rows)):
            row = rows[index]
            year, age = parse_axes(row, case)
            if year in rows_by_year or (rows_by_year and year <= max(rows_by_year)):
                raise ValueError('brochure_year_order_mismatch')
            observations = []
            for field, header in headers:
                key, column = field['key'], field['column']
                if method == 'take_cash' and key != 'cash_current':
                    continue
                bbox = table.rows[index].cells[column]
                if bbox is None:
                    raise ValueError('brochure_amount_cell_missing_bounds')
                observations.append({
                    'quantity': key, 'dividend_kind': field['kind'],
                    'tier': 'guaranteed' if '保证' in compact(header[-1]['raw']) else 'dividend',
                    'unit': field['unit'], **read_amount(row[column]),
                    'source': {'page': location['page'], 'bbox': bbox, 'table_bbox': table.bbox, 'headers': header},
                })
            rows_by_year[year] = {'age_at_year_end': age, 'observations': observations}
    return rows_by_year


def compile_brochure(body):
    """Called by the external publisher for previously reviewed dividend mappings."""
    evidence = BROCHURES.get(sha256(body).hexdigest())
    if not evidence:
        return {}
    result = {}
    with pdfplumber.open(BytesIO(body)) as pdf:
        for case in evidence['cases']:
            methods = {case['method']}
            if case.get('cash_reference'):
                methods.add('take_cash')
            result[case['id']] = dict(scenario=checked_text(pdf, case['scenario']),
                                      notes=[checked_text(pdf, note) for note in case['notes']],
                                      series={m:printed_rows(pdf,case,m) for m in sorted(methods)})
    return result


def read_brochure(compiled, parsed, source, filing, case_id, method, conditions, year):
    digest = parsed['source_sha256']
    ref = {
        **document_reference(source), 'sha256': digest,
        'parsed_path': f'/api/documents/{source["documentId"]}/parsed-content',
        'parsed_status': parsed['status'], 'layout_sha256': parsed.get('layout_sha256'),
        'document_version_id': parsed.get('document_version_id'),
    }
    result = {'source': ref, 'case_id': case_id, 'policy_year': year, 'status': 'unbound_brochure'}
    if (parsed.get('source_sha256') != digest or parsed.get('document_type') != 'brochure'
            or parsed.get('document_id') != source['documentId']):
        return {**result, 'status': 'brochure_hash_or_type_mismatch'}
    evidence = BROCHURES.get(digest)
    if evidence is None or filing_key(evidence['filing']) != filing_key(filing):
        return result
    result['available_cases'] = [
        {'id': case['id'], 'method': case['method'], 'conditions': case['inputs'],
         'cash_reference': case.get('cash_reference', False)}
        for case in evidence['cases']
    ]
    if case_id is None:
        return {**result, 'status': 'case_required'}
    case = next((case for case in evidence['cases'] if case['id'] == case_id), None)
    if case is None:
        return {**result, 'status': 'case_unknown'}
    result.update(conditions=case['inputs'], distribution=case['distribution'], method=method or case['method'],
                  display_decimals=case['display_decimals'], timing='policy_year_end')
    if method and method != case['method'] and not (method == 'take_cash' and case.get('cash_reference')):
        return {**result, 'status': 'dividend_method_mismatch'}
    if any(key not in case['inputs'] or case['inputs'][key] != value for key, value in conditions.items()):
        return {**result, 'status': 'case_conditions_mismatch'}
    saved = compiled.get(case_id, {})
    if result['method'] not in saved.get('series', {}):
        return {**result, 'status':'brochure_evidence_unresolved'}
    result['scenario_evidence'], result['footnotes'] = saved['scenario'], saved['notes']
    rows = {int(k):v for k,v in saved['series'][result['method']].items()}
    result['available_years'] = sorted(rows)
    if year not in rows:
        return {**result, 'status': 'policy_year_missing'}
    return {**result, 'status': 'available', **rows[year], 'scope': 'brochure_illustration'}
