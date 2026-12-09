"""Import a verified v1.0 model beside existing rules from a single audited official catalog row."""
import argparse
import asyncio
import html
import json
from math import isclose
from pathlib import Path
from urllib.parse import urlsplit

from .aia_adapter import _attachment_url
from .document_ingestion import DocumentIngestionService
from .downloader import download_pdf
from .external_cash_import import CASES, digest, prepare
from .formula_inputs import EVIDENCE_PREFIX
from .product_formulas import MySQLProductFormulaRepository
from .storage import MinioStorage


def _same_json(a, b):
    # MySQL's JSON double renderer can change a fitted coefficient by one ULP.
    if isinstance(a, float):
        return isinstance(b, (float, int)) and isclose(a, b, rel_tol=1e-15)
    if isinstance(a, dict):
        return isinstance(b, dict) and a.keys() == b.keys() and all(_same_json(v, b[k]) for k, v in a.items())
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(_same_json(v, w) for v, w in zip(a, b))
    return a == b


def _identity(ingestion, record, sha):
    with ingestion.product._connect() as con, con.cursor() as cur:
        cur.execute('SELECT id,company_id,name FROM product WHERE association_record_id=%s', (record,))
        rows = cur.fetchall()
        if len(rows) != 1:
            raise ValueError('Expected one local product for the association record')
        product = rows[0]
        cur.execute("SELECT id,sha256,storage_key FROM document WHERE product_id=%s AND type='cash_value_table' AND link_status='current'", (product['id'],))
        docs = cur.fetchall()
        if docs and (len(docs) != 1 or docs[0]['sha256'] != sha):
            raise ValueError('Local current cash-value document conflicts with the release')
    return product, docs[0] if docs else None


async def import_case(archive, layouts, catalog, case, repository, ingestion, storage):
    layout_path = layouts / f'{case}.layout.json'
    definition = prepare(archive, layout_path, case)
    sha = definition['source_sha256']
    product, document = _identity(ingestion, definition['association_record_id'], sha)
    pid = product['id']
    matches = [(p, row) for p in catalog for row in p['rows'] if row['productName'] == product['name']]
    if not matches:
        raise ValueError('Official catalog row missing')
    urls = {_attachment_url(row['cashValueTable']) for _, row in matches}
    if len(urls) != 1:
        raise ValueError('Ambiguous official catalog attachment')
    page, row = matches[0]
    url, = urls
    if urlsplit(url).hostname != 'www.aia.com.cn':
        raise ValueError('Unexpected official attachment host')
    if not document:
        candidate = dict(productIds=[pid], verifiedCompanyId=product['company_id'], type='cash_value_table',
                         downloadUrl=url, title=product['name']+' 现金价值表',
                         sourcePageUrl=page['sourcePageUrl'], snapshotKind='api_response',
                         sourceText=row['cashValueTable'], expectedSha256=sha,
                         snapshotHtml='<pre>'+html.escape(json.dumps(row, ensure_ascii=False))+'</pre>')
        receipt = await ingestion.ingest_candidate(product['company_id'],candidate,product_id=pid)
        if receipt.get('versionStatus') != 'current':
            raise ValueError(f'Original acquisition did not establish current attribution: {receipt.get("status")}')
        product, document = _identity(ingestion, definition['association_record_id'], sha)
    did = document['id']
    if digest((await storage.get(document['storage_key']))['body']) != sha:
        raise ValueError('Stored original failed independent digest check')
    body = layout_path.read_bytes()
    layout_sha = definition['layout_sha256']
    key = f'{EVIDENCE_PREFIX}{pid}/{did}/{sha}/{layout_sha}.json'
    await storage.put_if_absent(key, body, 'application/json')
    if digest((await storage.get(key))['body']) != layout_sha:
        raise ValueError('Stored layout digest mismatch')
    tables = list(definition['tables'].values())
    layout = json.loads(body)
    snap = dict(document_id=did, source_sha256=sha, layout_version=layout['schema'],layout_sha256=layout_sha,layout_key=key)
    evidence = []
    for table in tables:
        evidence.append(dict(**snap, page=table['page'], reference=dict(table_id=table['table_id'],
                             column_span=table['column_span']), quote=table['unit'],role='primary'))
    # A distinct source anchor isolates the external release from system-derived rules.
    position = dict(page=tables[0]['page'], location=dict(table_id=tables[0]['table_id']),
                    result_location=dict(external_parameter_set='cash_value_v1'))
    formula = dict(document_id=did,topic='external_cash_value_fit',title='外部现价参数 v1.0',
                   source_text=evidence[0]['quote'], definition=definition, review_status='supported',
                   source_position=position,evidence=evidence)
    scope = {did:dict(**snap,pages=sorted({t['page'] for t in tables}),complete=False)}
    ids = repository.save(pid,scope,[formula])
    read, = [r for r in repository.list_by_product(pid,topic=formula['topic']) if r['id'] in ids]
    if not _same_json(definition, read['definition']) or read['evidence'] != evidence:
        raise ValueError('Independent formula readback differs')
    return dict(case=case,product_id=pid,document_id=did,formula_id=read['id'],verified_tables=len(tables),
                cells=sum(t['verification']['cells'] for t in tables),source_sha256=sha)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('archive','layouts','catalog','env-file'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--case',type=int,choices=CASES,action='append',required=True)
    args = parser.parse_args()
    env = dict((k,v.strip().strip(chr(34)).strip(chr(39))) for line in args.env_file.read_text(encoding='utf-8-sig').splitlines()
               for k,sep,v in [line.partition('=')] if sep and not k.startswith('#'))
    url = env['DATABASE_URL']
    if urlsplit(url).path != '/baoxian_product':
        raise ValueError('Expected the authorized product database')
    storage = MinioStorage(env['MINIO_ENDPOINT'],int(env['MINIO_PORT']),env['MINIO_USE_SSL'].lower()=='true',
                           env['MINIO_ACCESS_KEY'],env['MINIO_SECRET_KEY'],env['MINIO_BUCKET'])
    import httpx
    async with httpx.AsyncClient(timeout=45) as client:
        async def download(url, **options):
            return await download_pdf(url, client=client, **options)
        ingestion = DocumentIngestionService(url,env['CRAWL_DATABASE_URL'],storage,download)
        repository = MySQLProductFormulaRepository(url)
        catalog = json.loads(args.catalog.read_bytes())
        for case in args.case:
            result = await import_case(args.archive,args.layouts,catalog,case,repository,ingestion,storage)
            print(json.dumps(result, ensure_ascii=False),flush=True)


if __name__ == '__main__':
    asyncio.run(main())
