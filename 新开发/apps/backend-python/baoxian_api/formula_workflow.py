
"""Extract evidence-backed formulas for one association record and read them back."""

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime
import json
from math import isfinite
import os
from pathlib import Path
import sys
from uuid import uuid4

from pymysql import MySQLError

from .agent_runtime.formula_extraction import run_formula_extraction
from .association_layouts import AttachmentError
from .numeric_artifacts import NumericTableArtifactRepository
from .documents import DocumentService, LayoutStorageError
from .formula_inputs import FormulaInputService, _coverage
from .formula_tree import build_formula_tree
from .product_formulas import FormulaSourceError, MySQLProductFormulaRepository, _reading_scope
from .products import ProductNotFoundError
from .storage import MinioStorage


_PRODUCT_FIELDS = ('termsno', 'product_id', 'index_record_id', 'company_id', 'company_name',
                   'product_name', 'filing_number', 'index_source_url')
_SNAPSHOT_FIELDS = {'source_sha256': 'source_sha256', 'layout_version': 'layout_schema',
                    'layout_sha256': 'layout_sha256', 'layout_key': 'layout_key'}


def _failure(receipt, stage, reason, error=None):
    receipt['status'] = 'failed'
    receipt['failure'] = {'stage': stage, 'reason': reason}
    if error is not None:
        receipt['failure']['detail'] = str(error)
    return receipt


def _matches_numeric_reference(artifact, reference):
    return (artifact is not None and all(
        reference.get(key) == artifact['source'][key]
        for key in ('document_id', 'source_sha256', 'layout_version', 'layout_sha256',
                    'layout_revision_id', 'payload_sha256')
    ) and any(segment['id'] == reference.get('segment') for segment in artifact['result']['segments']))


def _writeback_batch(prepared, extraction, limited):
    product_id = prepared['product_id']
    draft = extraction['draft']
    if extraction['sources']['product_id'] != product_id or draft['product_id'] != product_id:
        raise FormulaSourceError('formula_product_mismatch')

    documents = {item['document_id']: item for item in prepared['documents']}
    scope = _reading_scope(draft['reading_scope'])
    for document_id, reading in scope.items():
        item = documents.get(document_id)
        if (item is None or not item.get('original_verified') or item['layout'] is None
                or not item.get('layout_key')
                or any(reading.get(key) != item.get(field) for key, field in _SNAPSHOT_FIELDS.items())
                or reading['pages'] is None or not set(reading['pages']) <= set(item['coverage']['readable_pages'])):
            raise FormulaSourceError('formula_scope_mismatch')

    # An unread source can contain dependencies of rules from an earlier complete run.
    complete = not limited and scope.keys() == documents.keys() and all(
        reading['complete'] for reading in scope.values()
    )
    if not complete:
        for reading in scope.values():
            reading['complete'] = False

    formulas = deepcopy(draft['formulas'])
    for formula in formulas:
        if documents.get(formula.get('document_id'), {}).get('type') == 'rate_table':
            raise FormulaSourceError('rate_table_formula_outside_scope')
        for citation in formula['evidence']:
            document_id = citation['document_id']
            if document_id not in scope:
                raise FormulaSourceError('formula_citation_outside_scope')
            # The key comes from the trusted task scope, never the model submission.
            citation['layout_key'] = scope[document_id]['layout_key']
        for reference in formula['definition'].get('numeric_artifacts', []):
            artifact = prepared.get('published_numeric', {}).get(reference['artifact_id'])
            if reference['document_id'] not in scope or not _matches_numeric_reference(artifact, reference):
                raise FormulaSourceError('numeric_artifact_writeback_mismatch')
    return scope, formulas, complete


def _page_number(item):
    return item.get('page', item.get('page_number'))


async def read_product_formulas(inputs, repository, product_id, *, document_id=None, numeric_repository=None):
    """Read MySQL rows and resolve each citation against its immutable layout page."""
    rules = await asyncio.to_thread(repository.list_by_product, product_id, document_id=document_id)
    layouts = {}
    numeric = {}
    for rule in rules:
        pages = []
        for citation in rule['evidence']:
            key, digest = citation.get('layout_key'), citation['layout_sha256']
            number = citation['page']
            result = {'document_id': citation['document_id'], 'page_number': number,
                      'layout_key': key, 'reference': citation['reference']}
            try:
                if (key, digest) not in layouts:
                    layouts[key, digest] = await inputs.read_layout(key, digest)
                layout = layouts[key, digest]
                page = next((page for page in layout['pages'] if _page_number(page) == number), None)
                if page is None:
                    raise FormulaSourceError('citation_page_unavailable')
                result.update(status='read', page=page)
                reference = citation['reference']
                if isinstance(reference, dict):
                    for field, collection in (('block_id', 'blocks'), ('table_id', 'tables'),
                                              ('context_id', 'contexts')):
                        if field in reference:
                            result['entry'] = next(
                                (entry for entry in layout.get(collection, [])
                                 if _page_number(entry) == number and entry.get(field) == reference[field]), None,
                            )
                            if result['entry'] is None:
                                raise FormulaSourceError('citation_location_unavailable')
                            break
            except (ValueError, LayoutStorageError) as error:
                result.update(status='unavailable', reason=str(error))
            pages.append(result)
        rule['evidence_pages'] = pages
        if numeric_repository is not None:
            checked = []
            for reference in rule['definition'].get('numeric_artifacts', []):
                artifact_id = reference['artifact_id']
                if artifact_id not in numeric:
                    try:
                        numeric[artifact_id] = await numeric_repository.read(product_id, artifact_id)
                    except (ValueError, LayoutStorageError):
                        numeric[artifact_id] = None
                status = 'read' if _matches_numeric_reference(numeric[artifact_id], reference) else 'unavailable'
                checked.append({**reference, 'status': status})
            if checked:
                rule['numeric_artifact_readback'] = checked
    return rules


async def _published_numeric(prepared, repository, artifact_ids):
    if not artifact_ids:
        return {}
    if repository is None:
        raise FormulaSourceError('numeric_artifact_repository_required')
    documents = {item['document_id']: item for item in prepared['documents']}
    artifacts = {}
    selected = {}
    for artifact_id in dict.fromkeys(artifact_ids):
        if type(artifact_id) is not int or artifact_id < 1:
            raise FormulaSourceError('invalid_numeric_artifact_id')
        artifact = await repository.read(prepared['product_id'], artifact_id, include_layout=True)
        if artifact is None:
            raise FormulaSourceError('numeric_artifact_not_found')
        snapshot = artifact['source']
        document = documents.get(snapshot['document_id'])
        if (snapshot['product_id'] != prepared['product_id'] or document is None
                or not document.get('original_verified')
                or snapshot['source_sha256'] != document.get('source_sha256')
                or snapshot['layout_version'] != document.get('layout_schema')
                or artifact['layout']['document_version_id'] != document.get('document_version_id')):
            raise FormulaSourceError('numeric_artifact_snapshot_mismatch')
        key = (snapshot['layout_sha256'], snapshot['layout_revision_id'])
        if selected.setdefault(snapshot['document_id'], key) != key:
            raise FormulaSourceError('numeric_artifact_layout_conflict')
        artifacts[artifact_id] = artifact
    return artifacts


async def extract_and_save(inputs, repository, termsno, *, task_id, provider_config, output_dir=None,
                           document_ids=None, retained_manifest=None, compare_brochure=False, task_goal=None,
                           numeric_repository=None, numeric_artifact_ids=()):
    """Prepare the official inputs, run one Hermes turn, then save and verify its accepted draft."""
    receipt = {'task_id': task_id, 'termsno': termsno, 'saved_formula_ids': []}
    try:
        prepared = await inputs.prepare(termsno, document_ids=document_ids, retained_manifest=retained_manifest)
    except (ValueError, ProductNotFoundError, LayoutStorageError, MySQLError) as error:
        return _failure(receipt, 'prepare', 'formula_inputs_unavailable', error)
    try:
        if numeric_artifact_ids:
            artifacts = await _published_numeric(prepared, numeric_repository, numeric_artifact_ids)
            chosen = {item['source']['document_id']: item for item in artifacts.values()}
            documents = []
            for document in prepared['documents']:
                item = chosen.get(document['document_id'])
                if item is not None:
                    document = {**document, 'layout': item['layout'],
                                'layout_sha256': item['source']['layout_sha256'],
                                'layout_key': item['source']['layout_key'],
                                'coverage': _coverage(item['layout'], document['coverage']['expected_pages'])}
                documents.append(document)
            prepared = {**prepared, 'documents': documents, 'published_numeric': artifacts}
    except (ValueError, AttachmentError, LayoutStorageError, MySQLError) as error:
        return _failure(receipt, 'prepare', 'numeric_artifact_unavailable', error)
    product = receipt['product'] = {key: prepared[key] for key in _PRODUCT_FIELDS}

    try:
        extraction = await run_formula_extraction(
            prepared, task_id=task_id, provider_config=provider_config, input_service=inputs,
            output_dir=output_dir, compare_brochure=compare_brochure, task_goal=task_goal,
        )
    except (ValueError, OSError) as error:
        return _failure(receipt, 'extract', 'hermes_setup_failed', error)
    receipt['extraction'] = extraction
    budget_exit = extraction['budget']['exit_reason']
    if budget_exit is not None:
        return _failure(receipt, 'extract', budget_exit, extraction['hermes'].get('turn', {}).get('turn_exit_reason'))
    if extraction['hermes']['status'] != 'completed':
        return _failure(receipt, 'extract', 'hermes_not_completed')
    if not extraction['skill']['loaded']:
        return _failure(receipt, 'extract', 'formula_skill_not_loaded')
    if extraction['draft'] is None:
        return _failure(receipt, 'extract', 'formula_draft_not_accepted')
    if not extraction['draft']['reading_scope']:
        return _failure(receipt, 'extract', 'no_readable_formula_scope')

    try:
        scope, formulas, complete = _writeback_batch(prepared, extraction, document_ids is not None)
        latest = await inputs._index(termsno)
        if any(latest[field] != product[field] for field in ('product_id', 'index_record_id', 'company_id',
                                                            'filing_number')):
            raise FormulaSourceError('formula_index_changed')
        receipt['complete'] = complete
        receipt['saved_formula_ids'] = await asyncio.to_thread(
            repository.save, product['product_id'], scope, formulas,
        )
    except (ValueError, MySQLError) as error:
        return _failure(receipt, 'save', 'formula_write_rejected', error)

    try:
        receipt['formulas'] = await read_product_formulas(
            inputs, repository, product['product_id'], numeric_repository=numeric_repository if numeric_artifact_ids else None,
        )
    except MySQLError as error:
        return _failure(receipt, 'readback', 'formula_query_failed', error)
    rows = {rule['id']: rule for rule in receipt['formulas']}
    for formula_id in receipt['saved_formula_ids']:
        if formula_id not in rows or any(page['status'] != 'read' for page in rows[formula_id]['evidence_pages']):
            return _failure(receipt, 'readback', 'saved_formula_evidence_unavailable')
        if any(ref['status'] != 'read' for ref in rows[formula_id].get('numeric_artifact_readback', [])):
            return _failure(receipt, 'readback', 'saved_formula_numeric_artifact_unavailable')
    receipt['status'] = 'saved' if formulas else 'no_formulas'
    return receipt


def _json_output(value):
    def encode(item):
        if isinstance(item, datetime):
            return item.isoformat(timespec='seconds') + 'Z'
        raise TypeError(f'Unsupported receipt value: {type(item).__name__}')

    return json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2, default=encode) + '\n'


def _positive_id(value):
    number = int(value)
    if not 0 < number < 2**64:
        raise argparse.ArgumentTypeError('expected a positive MySQL identifier')
    return number


def _positive_seconds(value):
    seconds = float(value)
    if not isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError('expected positive finite seconds')
    return seconds


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    extract = commands.add_parser('extract', help='Resolve an association record, extract, save and read back')
    extract.add_argument('termsno', help='Exact association record identifier already present in the index')
    extract.add_argument('--numeric-artifact-id', action='append', type=_positive_id, default=[])
    extract.add_argument('--document-id', action='append', type=_positive_id,
                         help='Restrict to a current formal document (repeatable; partial writeback)')
    extract.add_argument('--retained-manifest', type=Path, help='Retained association pages for review')
    extract.add_argument('--compare-brochure', action='store_true', help='Request same-version brochure comparison')
    extract.add_argument('--task-goal', help='Calculation goal and relevant conditions for the selected product')
    extract.add_argument('--max-iterations', type=_positive_id, help='Override the Hermes iteration budget')
    extract.add_argument('--run-budget-seconds', type=_positive_seconds, help='Override the turn wall-clock budget')
    extract.add_argument('--provider-config', type=Path, required=True, help='JSON object of Hermes provider options')
    extract.add_argument('--hermes-source', type=Path, help='Pinned Hermes source directory, if outside PYTHONPATH')
    extract.add_argument('--hermes-home', type=Path, help='Explicit isolated Hermes home (default: inside run directory)')
    extract.add_argument('--output-dir', type=Path, required=True, help='Parent directory for per-run receipts and pages')
    read = commands.add_parser('read', help='Read current formulas and their immutable evidence pages')
    read.add_argument('product_id', type=_positive_id)
    read.add_argument('--document-id', type=_positive_id, help='Read formulas for a specific document, including history')
    tree = commands.add_parser('tree', help='Resolve current product formulas and published table references')
    tree.add_argument('product_id', type=_positive_id)
    args = parser.parse_args(argv)

    env = os.environ
    database_url = env.get('DATABASE_URL', '').strip()
    if not database_url:
        parser.error('DATABASE_URL is required')
    storage = MinioStorage(env.get('MINIO_ENDPOINT', '127.0.0.1'), int(env.get('MINIO_PORT', '9000')),
                           env.get('MINIO_USE_SSL', 'false') == 'true', env.get('MINIO_ACCESS_KEY', 'baoxian'),
                           env.get('MINIO_SECRET_KEY', 'baoxian_minio_dev'),
                           env.get('MINIO_BUCKET', 'baoxian-documents'))
    inputs = FormulaInputService(DocumentService(database_url, env.get('CRAWL_DATABASE_URL', database_url), storage))
    repository = MySQLProductFormulaRepository(database_url)
    numeric_repository = NumericTableArtifactRepository(inputs.documents)
    if args.command in ('read', 'tree'):
        try:
            formulas = asyncio.run(read_product_formulas(inputs, repository, args.product_id,
                                                         document_id=getattr(args, 'document_id', None),
                                                         numeric_repository=numeric_repository))
        except MySQLError as error:
            print(_json_output({'status': 'failed', 'reason': str(error)}), end='')
            return 1
        result = (build_formula_tree(args.product_id, formulas) if args.command == 'tree'
                  else {'product_id': args.product_id, 'formulas': formulas})
        print(_json_output(result), end='')
        return 0

    try:
        config = json.loads(args.provider_config.read_text(encoding='utf-8-sig'))
        if not isinstance(config, dict):
            raise ValueError('expected a JSON object')
    except (ValueError, OSError) as error:
        parser.error(f'invalid provider config: {error}')
    for option in ('max_iterations', 'run_budget_seconds'):
        override = getattr(args, option)
        if override is not None:
            config[option] = override
    if args.hermes_source is not None:
        source = args.hermes_source.resolve()
        if not (source / 'run_agent.py').is_file():
            parser.error('--hermes-source must contain run_agent.py')
        sys.path.insert(0, str(source))
    task_id = f'formula-{uuid4().hex}'
    run_dir = args.output_dir / task_id
    run_dir.mkdir(parents=True)
    env['HERMES_HOME'] = str((args.hermes_home or run_dir / 'hermes-home').resolve())
    receipt = asyncio.run(extract_and_save(
        inputs, repository, args.termsno, task_id=task_id, provider_config=config, output_dir=run_dir,
        document_ids=args.document_id, retained_manifest=args.retained_manifest, compare_brochure=args.compare_brochure,
        task_goal=args.task_goal, numeric_artifact_ids=args.numeric_artifact_id,
        numeric_repository=numeric_repository,
    ))
    path = run_dir / 'receipt.json'
    path.write_text(_json_output(receipt), encoding='utf-8')
    print(_json_output({'status': receipt['status'], 'receipt': str(path)}), end='')
    return int(receipt['status'] == 'failed')


if __name__ == '__main__':
    raise SystemExit(main())
