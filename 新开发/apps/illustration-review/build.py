"""Build a local review snapshot from archived business responses and exact source PDFs."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
import json
from functools import lru_cache
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit


APP = Path(__file__).resolve().parent
DEV = APP.parents[1]
ROOT = DEV.parent.parent
SEALED = (APP.parent/'seal.json').is_file()
OUTPUT = APP.parent if SEALED else DEV / '.runtime/illustration-review'
COHORT = DEV / '.runtime/full-illustration-50'
ARCHIVES = {
    'a': ROOT / 'illustration50-data-a/新开发/materials/full-illustration-50/data-a/products',
    'b': ROOT / 'illustration50-data-b/新开发/接入物料/full-illustration-50/data-b',
    'c': ROOT / 'illustration50-data-c/新开发/接入物料/完整演示/shard3',
}

# Explicit archive paths exclude failed, synthetic, historical and negative cases.
# The current-parse flag refers to the selected run, not to the PDF publication date.
PRODUCTS = {
    16: ('a','transport-*-response.json',False,'较年轻案例的合同延长至85年，第71–85年超出参考红利披露范围。'),
    17: ('a','business-entry-reg3-response.json.gz',True,'参考现金仅披露22年，首次缺年第11年。后续披露原值可读，累计计算在缺年后停止。'),
    20: ('c','current-text-20261211/business-current-*.json.gz',True,'成人正常演示。男性 40 岁、5 年交、年交 10 万元可查看 65 年完整红利表。更改保费可重新计算保证利益。'),
    23: ('c','completion/output-*.json.gz',False,'现金和交清输入仅覆盖部分年度，累息基数及入账时点待核。'),
    112: ('a','transport-*-response.json',False,''),
    114: ('b','coefficient-complete/output-*.json',False,''),
    115: ('c','completion/business-male*.json.gz',True,'主附险按说明书假设展示。部分演示列缺独立主险身故金额。'),
    122: ('b','normal/output-*.json.gz',False,''),
    162: ('a','business-entry-response.json.gz',False,'本案出表完整。原生现价另有80处原件井号，影响其他投保条件。'),
    163: ('b','normal/output-*.json.gz',False,'第7案第8年说明书现价与同版换算显示差1元，已接受并保留差异。'),
    164: ('c','v3/output-*.json',False,'五年披露现金可读。累积生息缺已核参数，另有一处原件间现价显示差1元。'),
    165: ('a','business-entry-final-response.json.gz',False,''),
    167: ('b','normal/output-*.json.gz',False,'本案出表完整。年龄0岁十年交第104年的男女两格原件井号保留为未决。'),
    213: ('a','transport-*-response.json.gz',False,''),
    214: ('b','normal/output-*.json.gz',True,'原案仅20年披露增额，其余年度及其他条件缺红利输入。案例2未披露累息率。'),
    215: ('c','completion/output-*.json.gz',False,'只展示已披露年度现金。1.75%是保证生存给付参数，累息率与时点无可用证据。'),
    217: ('c','completion/business-original.json.gz',True,'护理年领与终末期给付独立展示。后者缺主险保证身故与现金价值输入，说明书已披露原格仍可查看。'),
    220: ('b','normal/output-*.json.gz',True,'原案55年保证完整，19个年度的四列披露红利按原格展示。36年红利及累息率未披露。'),
    262: ('a','transport-*-response.json.gz',False,'终身合同按已披露年度展示，当前验收限成人年领。'),
    264: ('b','normal/output-*.json.gz',True,'65年保证完整，16个披露增额年度可换算。其余49年及其他条件缺非保证输入。'),
    265: ('c','final/output-*.json',False,'第11–17年缺现金输入，累计第18年不重开。增额责任绑定和出版累计取整口径待核。'),
    268: ('b','normal/output-*.json.gz',False,''),
    315: ('c','current-text-20261211/business-current-*.json.gz',True,''),
    316: ('a','transport-*-response.json',False,''),
    317: ('b','final-ef28ae3/unified-output-*.json',False,''),
    360: ('a','axis-transport-981d743-*-response.json.gz',False,'66年来源域仅16年披露当年现金，累计只支持连续前10年。真实终止边界待核。'),
    363: ('c','final/output-*.json.gz',False,'现金缺年，累计链从第11年起中断。未证累息和新条件独立事件金额保留缺项。'),
    364: ('a','axis-transport-981d743-*-response.json.gz',False,'65年来源域仅16年披露当年现金，1.75%年度复利只支持连续前10年。部分责任档位仅有数值核验。'),
    411: ('b','normal/output-*.json.gz',True,'已验原案六年直接增额和保证完整，其他条件的红利暂无对应披露。'),
    412: ('c','current-text-20261211/business-current-*.json.gz',True,'原情景完整。十格原表整数与反推现金的差异保留，出版取整模式待核。'),
    415: ('b','normal/output-*.json.gz',True,'新条件年度红利缺证，累息率未披露，出版身故列的现价及给付时点未唯一核定。'),
}
PARTIAL = {16,17,20,23,162,164,214,215,217,220,264,265,360,363,364,415,115}
GAP_STATES = {'unverified', 'missing_input', 'missing_source', 'unavailable', 'unresolved', 'pending', 'unsupported'}


def read(path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.suffix == '.gz' else raw)


def save(path, payload):
    path.write_text(json.dumps(payload, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')


def select(mapping, *fields):
    return {key: mapping[key] for key in fields if mapping.get(key) is not None}


def make_case(path, product_id):
    result = read(path)
    assert result['product_id'] == product_id, path
    if 'publication_tables' not in result:
        raise ValueError(f'Archive has no publication tables: {path}')
    case = format_case(result, archive=path.name)
    assert case['tables'], path
    return case


@lru_cache(maxsize=16)
def note_layouts(product_id, document_id, digest):
    if SEALED:
        from edition_notes import note_layouts as scoped
        return scoped(product_id, document_id, digest)
    layouts = []
    for folder in ('current-text-20261211-195538','prospectus-current-20261211'):
        for path in (COHORT / folder / 'layouts').glob(f'{product_id}-{document_id}-*.json'):
            data = read(path)
            if data.get('document_id') == document_id and data.get('source_sha256') == digest:
                layouts.append(data)
    return layouts


def complete_note(block,layouts):
    raw = block.get('raw_text')
    if not raw:
        return None
    compact = lambda value: re.sub(r'\s+','',value)
    heading = re.compile(r'^\s*(?:\d{1,2}[.．、](?!\d)|[一二三四五六七八九十]+[、.．]|(?:注|说明|重要提示|本公司声明)\s*[：:])')
    for layout in layouts:
        pages = [p for p in layout['pages'] if p['page_number'] == block['page_number']]
        if not pages:
            continue
        lines = pages[0].get('raw_text','').splitlines()
        for i,line in enumerate(lines):
            if compact(raw) not in compact(line):
                continue
            start = next((j for j in range(i,max(-1,i-7),-1) if heading.match(lines[j])),None)
            if start is not None:
                stop = next((j for j in range(i+1,min(len(lines),i+8)) if heading.match(lines[j])),min(len(lines),i+3))
                expanded = '\n'.join(lines[start:stop]).strip()
                if len(expanded) <= 850:
                    return expanded
    return raw


def footnote_text(product_id, table, publication):
    ref = table.get('source_ref')
    source = publication.get('sources',{}).get(ref,{})
    if SEALED:
        from edition_notes import paths, scoped_notes
        layout = paths().get(str(product_id),{}).get('brochure')
        if layout and layout['layout_sha256'] == source.get('layout_sha256'):
            return scoped_notes(product_id,table,publication)
    doc_id = source.get('document_id')
    layouts = note_layouts(product_id,doc_id,source.get('source_sha256')) if doc_id else []
    blocks = {block['block_id']:block for layout in layouts for block in layout.get('blocks',[])}
    notes = {}
    pages = set()
    for row in table['rows']:
        for cell in row['cells'].values():
            original = cell.get('original') or {}
            if original.get('source_ref') == ref and (page := (original.get('location') or {}).get('page')):
                pages.add(page)
    for col in table['columns']:
        for key in col.get('evidence_refs', []):
            item = publication.get('evidence',{}).get(key,{})
            if item.get('source_ref') == ref and (item.get('reference') or {}).get('table_id') and item.get('page'):
                pages.add(item['page'])
    for key in table.get('footnotes', []):
        block_id = key.removeprefix('block-') if isinstance(key,str) else ''
        evidence = publication.get('evidence',{}).get(key,{}) if isinstance(key,str) else key
        block = blocks.get(block_id) or {}
        text = complete_note(block,layouts) or evidence.get('quote') or evidence.get('text')
        if not text and isinstance(key,str) and not re.fullmatch(r'(?:block-)?[a-z0-9_-]{16,}',key):
            text = key if re.search(r'[\u3400-\u9fff]',key) else None
        if text:
            page = block.get('page_number') or evidence.get('page')
            if page and (evidence.get('source_ref') or ref) == ref:
                pages.add(page)
            notes[text] = dict(text=text,page=page,source_ref=evidence.get('source_ref') or ref)
    if layouts and pages:
        # Only label-led remarks on the table page or its immediate continuation.
        nearby = pages | {max(pages)+1}
        for page in layouts[0].get('pages',[]):
            if page['page_number'] not in nearby:
                continue
            lines = page.get('raw_text','').splitlines()
            for i,line in enumerate(lines):
                if not re.match(r'^\s*(注|注释|备注|说明|重要提示|本公司声明)\s*[：:]',line):
                    continue
                paragraph = [line.strip()]
                for fragment in lines[i+1:]:
                    if re.match(r'^\s*(?:[一二三四五六七八九十]+[、.．]|[-—－]\s*\d+\s*[-—－]|\d+\s+\d+\s+\d+)',fragment):
                        break
                    paragraph.append(fragment.strip())
                text = '\n'.join(paragraph).strip()
                if len(text)>4:
                    compact = re.sub(r'\s+','',text)
                    notes = {k:v for k,v in notes.items() if re.sub(r'\s+','',k) not in compact}
                    notes[text] = dict(text=text,page=page['page_number'],source_ref=ref)
    return list(notes.values())


def format_case(result, *, archive=None, projected=None):
    from evidence_policy import align_display_amount, display_precision

    publication = result.get('publication_tables') or {}
    pid = result['product_id']
    if pid == 17 and publication.get('tables'):
        from product17 import compact_archive_sources
        compact_archive_sources(publication)
    tables = []
    for table in publication.get('tables', []):
        columns = table['columns']
        precisions = [display_precision(projected,table,column) for column in columns]
        indexed = []
        missing = 0
        for row in table['rows']:
            cells = []
            for column, precision in zip(columns,precisions,strict=True):
                cell = row['cells'][column['column_key']]
                binding = cell.get('binding') or column.get('binding') or {}
                value = select(cell, 'amount', 'value', 'status', 'source_ref', 'evidence_refs', 'original',
                               'display_origin', 'difference', 'calculated_amount', 'missing_components', 'original_cell')
                if cell.get('reason') or binding.get('reason'):
                    value['reason'] = cell.get('reason') or binding['reason']
                if isinstance(cell.get('calculation'), dict):
                    value['calculation'] = select(cell['calculation'], 'amount', 'reason', 'status', 'difference',
                                                  'unrounded_amount', 'unrounded_difference')
                if approximation := align_display_amount(cell, precision):
                    value['approximation'] = approximation
                value['gap'] = (cell.get('amount') is None and cell.get('value') is None and
                                cell.get('status') in GAP_STATES)
                if approximation and cell.get('reason') == 'display_rounding_rule_unverified':
                    value['gap'] = approximation['comparison'] == 'different'
                    if value['gap']:
                        value['reason'] = 'display_amount_differs_from_original'
                    else:
                        value.pop('reason',None)
                        value['status'] = 'matched_at_source_precision' if approximation['comparison'] == 'matched' else 'approximate_display'
                missing += value['gap']
                cells.append(value)
            indexed.append(dict(year=row['policy_year'], cells=cells))
        tables.append({**select(table, 'table_key', 'case_id', 'title', 'source_ref', 'conditions_match', 'footnotes'),
                       'footnote_text':footnote_text(result['product_id'],table,publication),
                       'missing': missing, 'columns': [select(c, 'column_key', 'label', 'headers', 'unit',
                                                             'category', 'scenario', 'evidence_refs') for c in columns],
                       'rows': indexed})
    sources = {str(k): select(v, 'document_id', 'source_sha256', 'layout_sha256')
               for k, v in publication.get('sources', {}).items() if isinstance(v, dict)}
    scenario_reason = next((result[key]['reason'] for key in ('direct_addition','fixed_cash_dividend')
                            if (result.get(key) or {}).get('reason')), None)
    case = {**select(result, 'conditions', 'year_scope', 'guarantee_status', 'non_guaranteed_status', 'release_id'),
            'archive': archive, 'publication_status': publication.get('status'), 'sources': sources,
            'scenario_reason': scenario_reason,
            'evidence': publication.get('evidence', {}), 'pending': publication.get('pending', []), 'tables': tables}
    if pid == 17 and tables:
        from product17 import add_dividend_sources
        add_dividend_sources(case,result)
    if pid == 20 and tables:
        from product20 import explain
        explain(case,result)
    return case


def fetch_originals(documents, directory):
    from dotenv import dotenv_values
    from minio import Minio
    import pymysql

    env = dotenv_values(DEV / '.env', encoding='utf-8-sig')
    dsn = urlsplit(env['DATABASE_URL'])
    ids = sorted(documents)
    with pymysql.connect(host=dsn.hostname, port=dsn.port or 3306, user=unquote(dsn.username),
                         password=unquote(dsn.password), database=unquote(dsn.path.lstrip('/')),
                         charset='utf8mb4', cursorclass=pymysql.cursors.DictCursor, connect_timeout=10) as conn:
        with conn.cursor() as cur:
            cur.execute('START TRANSACTION READ ONLY')
            cur.execute('SELECT id,sha256,storage_key,filename,mime_type FROM document WHERE id IN ('
                        + ','.join(['%s'] * len(ids)) + ')', ids)
            records = cur.fetchall()
        conn.rollback()
    client = Minio(f"{env['MINIO_ENDPOINT']}:{env['MINIO_PORT']}", access_key=env['MINIO_ACCESS_KEY'],
                   secret_key=env['MINIO_SECRET_KEY'], secure=env.get('MINIO_USE_SSL', '').lower() == 'true')

    def download(record):
        doc_id = record['id']
        target = directory / f'{doc_id}.pdf'
        assert record['sha256'] == documents[doc_id]['sha'], f'document version changed: {doc_id}'
        if target.exists() and sha256(target.read_bytes()).hexdigest() == record['sha256']:
            return doc_id
        obj = client.get_object(env['MINIO_BUCKET'], record['storage_key'])
        try:
            content = obj.read()
        finally:
            obj.close()
            obj.release_conn()
        assert content.startswith(b'%PDF-') and sha256(content).hexdigest() == record['sha256'], f'wrong PDF: {doc_id}'
        target.write_bytes(content)
        return doc_id

    with ThreadPoolExecutor(max_workers=8) as executor:
        return set(executor.map(download, records))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archived-only', action='store_true', help='Use already verified local PDF copies only')
    args = parser.parse_args()
    data = OUTPUT / 'data'
    pdf_dir = OUTPUT / 'originals'
    data.mkdir(parents=True, exist_ok=True)
    pdf_dir.mkdir(exist_ok=True)
    cohort = {p['product_id']: p for p in read(COHORT / 'cohort.json')['products']}
    latest = {}
    for source in read(COHORT / 'current-text-20261211-195538/manifest.json')['sources']:
        latest.setdefault(source['product_id'], {})[source['type']] = source
    catalog, reports, documents = [], {}, {}
    for pid, (group, pattern, current, note) in sorted(PRODUCTS.items()):
        product = cohort[pid]
        paths = sorted((ARCHIVES[group] / str(pid)).glob(pattern))
        if not paths:
            raise FileNotFoundError(f'No archived business response for product {pid}: {pattern}')
        cases = [make_case(path, pid) for path in paths]
        docs = {row['id']: dict(id=row['id'], type=row['type'], name=row['filename'], sha=row['sha256'])
                for row in product['current_documents'] if row['type'] in ('clause','prospectus','rate_table','cash_value_table')}
        for row in latest[pid].values():
            docs[row['document_id']] = dict(id=row['document_id'], type=row['type'], name=row['filename'], sha=row['source_sha256'])
        for case in cases:
            for ref, source in case['sources'].items():
                doc_id = source.get('document_id')
                digest = source.get('source_sha256')
                if doc_id and digest and doc_id not in docs:
                    docs[doc_id] = dict(id=doc_id, type=ref, name=f'演示原件 #{doc_id}', sha=digest)
                if doc_id and digest and docs[doc_id]['sha'] != digest:
                    raise ValueError(f'Response PDF digest mismatch for {pid}/{doc_id}')
        documents.update(docs)
        entry = dict(id=pid, name=product['name'], company=product['company'], partial=pid in PARTIAL,
                     current=current, cases=len(cases), note=note)
        catalog.append(entry)
        reports[pid] = dict(**entry, scenarios=cases, documents=list(docs.values()))
    if args.archived_only:
        available = {doc_id for doc_id, doc in documents.items()
                     if (path := pdf_dir / f'{doc_id}.pdf').exists() and sha256(path.read_bytes()).hexdigest() == doc['sha']}
    else:
        available = fetch_originals(documents, pdf_dir)
    for pid, report in reports.items():
        for doc in report['documents']:
            doc['available'] = doc['id'] in available
        save(data / f'{pid}.json', report)
    save(data / 'catalog.json', catalog)
    print(f'{len(catalog)} products, {sum(p["cases"] for p in catalog)} scenarios, {len(available)}/{len(documents)} verified PDFs')


if __name__ == '__main__':
    main()
