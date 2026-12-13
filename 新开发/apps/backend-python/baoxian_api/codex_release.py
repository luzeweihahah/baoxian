"""External product release. Only the final conditional head write changes serving visibility."""
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .codex_checks import check_numeric, check_text, digest, encode, require, verify_original_values
from .documents import TEXT_LAYOUT_TYPES, _check_saved_layout
from .published_materials import SCHEMA, inventory, object_key, pointer


def _load(path):
    return json.loads(path.read_bytes())


def _save(path, value):
    body = encode(value)
    with path.open('xb') as out:
        out.write(body)
    return digest(body)


async def export_sources(documents, product_id, path):
    rows = await documents._current_layout_documents(product_id)
    require(rows, 'no_current_documents')
    path.mkdir(parents=True, exist_ok=False)
    head = await documents.storage.get_if_present(pointer(product_id))
    for row in rows:
        body = (await documents.get_file(row['id']))['body']
        require(digest(body) == row['sha256'], 'source_hash_mismatch')
        (path / f"{row['id']}.pdf").write_bytes(body)
    return _save(path/'inventory.json', dict(product_id=product_id, documents=inventory(rows),
                                             previous_etag=head['etag'] if head else None))


def freeze(source, blind):
    """Reads original PDFs and independent work only, never candidate data or production tables."""
    import pypdfium2 as pdf
    catalog = _load(source/'inventory.json')
    review = _load(blind/'review.json')
    require(review['reviewer'].strip() and not review['unresolved'], 'blind_review_incomplete')
    require(review['documents'].keys() == catalog['documents'].keys(), 'blind_inventory_mismatch')
    required = {'clause','prospectus','rate_table','cash_value_table'}
    missing = required - {kind for kind, _ in catalog['documents'].values()}
    require(missing == set(review['not_applicable']) and all(isinstance(v,str) and v.strip() for v in review['not_applicable'].values()),
            'unaccounted_material_types')
    require(review['formulas'] or review.get('no_formula_reason','').strip(), 'missing_formula_review')
    refs = {}
    for id_, (kind, sha) in catalog['documents'].items():
        data = (source/f'{id_}.pdf').read_bytes()
        item = review['documents'][id_]
        require(item['source_sha256'] == sha == digest(data), 'wrong_source')
        mode = item['mode']
        with pdf.PdfDocument(data) as doc:
            pages = len(doc)
            require(pages and pages == item['page_count'], 'page_count_mismatch')
        if kind not in TEXT_LAYOUT_TYPES:
            require(mode == 'numeric', 'expected_numeric')
            ref = blind/f'{id_}.jsonl.gz'
            verify_original_values(data, ref)
            refs[id_] = digest(ref.read_bytes())
        elif kind == 'clause':
            require(mode == 'sections' and item['semantics']['sections'], 'missing_clause_structure')
        elif mode == 'native':
            from .independent_audit.source import rebuild
            reference = rebuild(data)
            require(not reference['issues'], f"blind_pdf_issues {reference['issues'][:3]}")
            refs[id_] = _save(blind/f'{id_}.ref.json', reference)
        elif mode == 'picture':
            from .independent_audit.picture_source import prepare, freeze as freeze_pixels
            with TemporaryDirectory() as tmp:
                raw = prepare(data, Path(tmp)/'render')
                reference = freeze_pixels(raw, _load(blind/f'{id_}.pixels.json'))
            refs[id_] = _save(blind/f'{id_}.ref.json', reference)
        else:
            raise ValueError('unsupported_brochure_mode')
    return _save(blind/'freeze.json', dict(catalog=catalog, review=review, references=refs))


def formula_view(snapshot):
    # Blind review cannot predict storage IDs minted by publication.
    def logic(value):
        if isinstance(value, list):
            return [logic(v) for v in value]
        if not isinstance(value, dict):
            return value
        return {k: ([{field:r[field] for field in ('document_id','segment') if field in r}
                     for r in v] if k == 'numeric_artifacts' else logic(v)) for k,v in value.items()}

    return [dict(document_id=f['document_id'], topic=f['topic'], title=f['title'],
                 definition=logic(f['definition']), pages=[[e['document_id'], e['page']] for e in f['evidence']])
            for f in snapshot['formulas']]


def staging_reader(documents, database_url, *, include_formulas=True):
    from .formula_inputs import FormulaInputService
    from .formula_workflow import read_product_formulas
    from .product_formulas import MySQLProductFormulaRepository
    inputs = FormulaInputService(documents)
    repository = MySQLProductFormulaRepository(database_url)

    async def read_formulas(product_id, numeric=None, cache=None):
        if include_formulas:
            return await read_product_formulas(inputs, repository, product_id, numeric_repository=numeric,
                                               numeric_cache=cache)
        return []

    try:
        from .numeric_artifacts import NumericTableArtifactRepository
    except ModuleNotFoundError as exc:
        if exc.name != __package__ + '.numeric_artifacts':
            raise
        numeric = None
    else:
        numeric = NumericTableArtifactRepository(documents, current_only=True)

    async def read(product_id):
        if numeric is None:
            return dict(formulas=await read_formulas(product_id), rates=[],
                        gaps=['当前后端未安装归一费率产物读取模块'])
        numeric_cache = {}
        formulas = await read_formulas(product_id, numeric, numeric_cache)
        from pymysql.err import ProgrammingError
        try:
            records = await asyncio.to_thread(documents._query, documents.product, """
                SELECT a.id FROM numeric_table_artifact a JOIN document d
                  ON a.document_id=d.id AND a.product_id=d.product_id AND a.source_sha256=d.sha256
                WHERE a.product_id=%s AND d.type IN ('rate_table', 'cash_value_table') AND d.link_status='current'
                ORDER BY a.id
            """, (product_id,))
        except ProgrammingError as error:
            if error.args[0] != 1146:
                raise
            return dict(formulas=formulas, rates=[], gaps=['当前产品库缺少数值产物登记表'])
        rates, cash_values, failures = [], [], []
        from .documents import LayoutStorageError
        for record in records:
            try:
                if record['id'] not in numeric_cache:
                    numeric_cache[record['id']] = await numeric.read(product_id, record['id'])
                artifact = numeric_cache[record['id']]
                if artifact:
                    (rates if artifact['result']['document_type'] == 'premium_rate' else cash_values).append(artifact)
            except (ValueError, LayoutStorageError):
                failures.append(f"数值产物 {record['id']} 未通过读回校验")
        return dict(formulas=formulas, rates=rates, cash_values=cash_values, gaps=failures)
    return read


async def collect(documents, database_url, product_id, selection):
    from .formula_workflow import _json_output
    rows = await documents._current_layout_documents(product_id)
    snapshot = await staging_reader(documents, database_url)(product_id)
    require(not snapshot['gaps'], 'staging_read_failed')
    for name in ('rates', 'cash_values'):
        snapshot[name] = [a for a in snapshot[name] if a['artifact_id'] in selection]
    actual = [a['artifact_id'] for name in ('rates', 'cash_values') for a in snapshot[name]]
    require(sorted(actual) == sorted(selection), 'unknown_artifact_selection')
    texts = {str(row['id']): await documents.get_saved_layout(row['id']) for row in rows
             if row['type'] in TEXT_LAYOUT_TYPES}
    return rows, texts, json.loads(_json_output(snapshot))


def fingerprint(rows, texts, snapshot, *, payload=None):
    return dict(documents=inventory(rows), texts={k:digest(v) for k,v in texts.items()},
                snapshot=digest(encode(snapshot) if payload is None else payload))


def audit(product_id, staged, blind, pin, candidate):
    raw = (blind/'freeze.json').read_bytes()
    require(digest(raw) == pin, 'blind_freeze_mismatch')
    frozen = json.loads(raw)
    catalog, review = frozen['catalog'], frozen['review']
    rows, texts, snapshot = staged
    inputs = fingerprint(*staged)
    require(product_id == catalog['product_id'] and catalog['documents'] == inputs['documents']
            and rows and candidate['product_id'] == product_id, 'product_inventory_changed')
    require(candidate['author'].strip() and candidate['author'].strip() != review['reviewer'].strip(),
            'separate_reviewer_required')
    require(candidate['not_applicable'] == review['not_applicable']
            and candidate.get('no_formula_reason') == review.get('no_formula_reason'), 'scope_disagreement')
    require(not candidate['unresolved'] and candidate['inputs'] == inputs, 'candidate_changed')
    require(not snapshot['gaps'] and candidate['documents'].keys() == review['documents'].keys(),
            'incomplete_candidate')
    require(sorted(map(encode, formula_view(snapshot))) == sorted(map(encode, review['formulas'])), 'formula_logic_or_citations_differ')
    artifacts = snapshot['rates'] + snapshot['cash_values']
    numeric = {str(a['source']['document_id']): a for a in artifacts}
    require(len(numeric) == len(artifacts) and not numeric.keys() & texts.keys()
            and numeric.keys() | texts.keys() == review['documents'].keys(), 'duplicate_or_missing_artifact')
    for rule in snapshot['formulas']:
        require(rule['review_status'] == 'supported' and rule['evidence']
                and len(rule['evidence_pages']) == len(rule['evidence'])
                and all(e['status'] == 'read' for e in rule['evidence_pages']), 'unverified_formula')
        for ref in rule.get('numeric_artifact_readback', []):
            require(ref['status'] == 'read' and ref['artifact_id'] in [a['artifact_id'] for a in artifacts],
                    'formula_points_outside_release')
        for ref in rule['evidence']:
            id_ = str(ref['document_id'])
            sha = inputs['texts'][id_] if id_ in texts else numeric[id_]['source']['layout_sha256']
            require(sha == ref['layout_sha256'] and catalog['documents'][id_][1] == ref['source_sha256'],
                    'formula_layout_mismatch')
    reports = {}
    for row in rows:
        id_ = str(row['id'])
        item = review['documents'][id_]
        meaning = item['semantics']
        require(meaning and encode(meaning) == encode(candidate['documents'][id_]), 'semantic_disagreement '+id_)
        if id_ in numeric:
            ref = blind/f'{id_}.jsonl.gz'
            require(digest(ref.read_bytes()) == frozen['references'][id_], 'numeric_witness_changed')
            source = numeric[id_]['source']
            require(source['product_id'] == product_id and source['source_sha256'] == row['sha256'],
                    'numeric_source_mismatch')
            reports[id_] = check_numeric(ref, numeric[id_]['result'], item['page_count'])
        else:
            layout = _check_saved_layout(texts[id_], row)
            require(layout['document_id'] == row['id'] and layout['status'] in ('completed','completed_with_warnings')
                    and layout['page_count'] == item['page_count']
                    and [p['page_number'] for p in layout['pages']] == list(range(1,item['page_count']+1))
                    and all(p['status'] not in ('failed','needs_ocr','not_processed_limit') for p in layout['pages'])
                    and isinstance(layout['chunks'],list) and layout['chunks'], 'incomplete_text '+id_)
            reference = meaning
            if row['type'] == 'prospectus':
                body = (blind/f'{id_}.ref.json').read_bytes()
                require(digest(body) == frozen['references'][id_], 'illustration_witness_changed')
                reference = json.loads(body)
            reports[id_] = check_text(reference, layout, item['mode'], meaning)
    return dict(schema=SCHEMA, product_id=product_id, **candidate['inputs'], blind_sha256=pin,
                candidate_sha256=digest(encode(candidate)), reviewer=review['reviewer'], author=candidate['author'],
                checks=reports, previous_etag=catalog['previous_etag'])


async def publish(documents, staged, report):
    product_id = report['product_id']
    rows, texts, snapshot = staged
    payload = encode(snapshot)
    inputs = fingerprint(*staged, payload=payload)
    require(inputs == {k:report[k] for k in ('documents','texts','snapshot')}, 'changed_after_check')
    storage = documents.storage
    async def save(body, sha=None):
        sha = sha or digest(body)
        key = object_key(product_id, sha)
        await storage.put_if_absent(key, body, 'application/json')
        require((await storage.get(key))['body'] == body, 'object_readback_failed')
        return sha

    for key, body in texts.items():
        await save(body,inputs['texts'][key])
    await save(payload,inputs['snapshot'])
    from .dividend.brochure import BROCHURES, compile_brochure
    dividends = {}
    for row in rows:
        if row['type'] == 'prospectus' and row['sha256'] in BROCHURES:
            pdf = (await documents.get_file(row['id']))['body']
            require(digest(pdf) == row['sha256'], 'dividend_pdf_changed')
            dividends[str(row['id'])] = compile_brochure(pdf)
    release = await save(encode(dict(report, dividends=dividends)))
    require(inventory(await documents._current_layout_documents(product_id)) == inputs['documents'], 'catalog_changed')
    key = pointer(product_id)
    head = encode(dict(release=release, published_at=datetime.now(timezone.utc).isoformat()))
    if report['previous_etag'] is None:
        ok = await storage.put_if_absent(key, head, 'application/json')
    else:
        ok = await storage.put_if_match(key, head, 'application/json', report['previous_etag'])
    require(ok, 'concurrent_release')
    require((await storage.get(key))['body'] == head, 'head_readback_failed')
    return release
