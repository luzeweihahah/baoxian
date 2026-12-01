"""Task-scoped Hermes formula extraction. Return a validated draft for the caller to save."""

import asyncio
from collections import defaultdict
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from threading import RLock

from ..association_layouts import _read_verified_object
from ..product_formulas import _formula_payload, _id, _reading_scope
from .artifacts import _range
from .formula_fitting import check_interpolation
from .hermes_host import run_hermes
from .numeric_tables import normalize_numeric_tables


SKILL_NAME = 'insurance-formula-extraction'
SKILL_PATH = Path(__file__).with_name('skills') / SKILL_NAME
_INTEGER = {'type': 'integer', 'minimum': 1}
_OBJECT = {'type': 'object'}
_STRING = {'type': 'string'}
_REFERENCE = {'anyOf': [_INTEGER, _STRING]}


def _array(items):
    return {'type': 'array', 'items': items}


def _document_id(value):
    if isinstance(value, str) and 0 < len(value) <= 20 and value[0] != '0' and value.isascii() and value.isdecimal():
        number = int(value)
        if _id(number):
            return number
    return value


class _ReadingScopeError(ValueError):
    def __init__(self, reason, **details):
        super().__init__(reason)
        self.details = details


def _tool(handler, description, properties, *, required=()):
    def call(arguments):
        with handler.__self__.lock:
            try:
                if 'document_id' in arguments:
                    arguments = {**arguments, 'document_id': _document_id(arguments['document_id'])}
                return handler(**arguments)
            except _ReadingScopeError as error:
                return {'status': 'failed', 'reason': str(error), **error.details}
            except (ValueError, KeyError, TypeError, IndexError) as error:
                return {'status': 'failed', 'reason': str(error)}

    return {'schema': {'name': handler.__name__, 'description': description, 'parameters': {
        'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False,
    }}, 'handler': call}


def _page(item):
    return item.get('page', item.get('page_number'))


def _stage_skill():
    # The host contract requires a caller-owned, isolated Hermes home.
    home = os.environ.get('HERMES_HOME')
    if not home:
        raise ValueError('isolated_hermes_home_required')
    if not (SKILL_PATH / 'SKILL.md').is_file():
        raise ValueError('formula_skill_missing')
    files = {}
    for source in sorted(SKILL_PATH.rglob('*.md')):
        relative = source.relative_to(SKILL_PATH)
        destination = Path(home) / 'skills' / SKILL_NAME / relative
        body = source.read_bytes()
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            with destination.open('xb') as file:
                file.write(body)
        except FileExistsError:
            if destination.read_bytes() != body:
                raise ValueError(f'formula_skill_conflict: {relative.as_posix()}') from None
        files[relative.as_posix()] = sha256(body).hexdigest()
    return files


class _ScopedNumericLayout:
    """Supply the existing normalizer with the frozen source and its allowed pages."""

    def __init__(self, item, layout):
        self.layout = layout
        self.source_sha256 = item['source_sha256']
        self.base_version_id = item['layout_sha256']
        self.pages = item['coverage']['readable_pages']

    def read_layout(self, version_id):
        if version_id != self.base_version_id:
            raise ValueError('layout_version_mismatch')
        return self.layout

    def _check_evidence(self, evidence, layout):
        for ref in evidence:
            page = ref['page']
            if (not _id(page) or page not in self.pages
                    or ref.get('source_sha256', self.source_sha256) != self.source_sha256):
                raise ValueError('normalization_evidence_outside_scope')
            for field, collection in (('table_id', 'tables'), ('context_id', 'contexts')):
                if field in ref and not any(ref[field] == item[field] and _page(item) == page
                                            for item in layout.get(collection, [])):
                    raise ValueError('normalization_evidence_outside_scope')


class _FormulaTask:
    def __init__(self, prepared, original_reader, output_dir):
        self.lock = RLock()
        self.prepared = prepared
        self.documents = {item['document_id']: item for item in prepared['documents']}
        self.documents.update({f"retained:{item['type']}:{item['attachment_id']}": item
                               for item in prepared.get('retained_attachments', [])})
        self.read_pages = defaultdict(set)
        self.full_pages = defaultdict(set)
        self.table_ranges = defaultdict(list)
        self.reads = []
        self.normalizations = []
        self.checks = []
        self.draft = None
        self.original_reader = original_reader
        self.output_dir = output_dir

    def _document(self, document_id):
        if not (_id(document_id) or isinstance(document_id, str)) or document_id not in self.documents:
            raise ValueError('document_outside_formula_scope')
        return self.documents[document_id]

    def list_formula_sources(self):
        fields = ('type', 'attachment_id', 'source_kind', 'source_sha256', 'layout_schema',
                  'layout_key', 'layout_sha256', 'document_version_id', 'coverage', 'reason')
        return {'status': 'available', 'product_id': self.prepared['product_id'],
                'missing_document_types': self.prepared.get('missing_document_types', []),
                'documents': [{'document_id': document_id, 'review_only': isinstance(document_id, str),
                               **{field: item[field] for field in fields if field in item}}
                              for document_id, item in self.documents.items()]}

    def read_formula_layout(self, document_id, page=None, table_id=None, rows=None, columns=None):
        item = self._document(document_id)
        layout = item['layout']
        coverage = item['coverage']
        source = {'document_id': document_id, 'layout_version': item.get('layout_schema'),
                  'source_sha256': item.get('source_sha256'), 'layout_sha256': item.get('layout_sha256')}
        target = {**source, 'page': page, 'table_id': table_id}
        if page is not None and (not _id(page) or page > coverage['expected_pages']):
            raise ValueError('page_outside_document')
        if page is not None and page not in coverage['readable_pages']:
            status = 'missing' if page in coverage['missing_pages'] else 'unreadable'
            receipt = {**target, 'status': status}
            self.reads.append(receipt)
            return receipt
        if layout is None:
            return {**source, 'status': 'unavailable', 'coverage': coverage, 'reason': item.get('reason')}
        tables = layout.get('tables', [])
        if table_id is not None:
            if page is None:
                raise ValueError('table_page_required')
            table = next((table for table in tables if table_id == table['table_id'] and _page(table) == page), None)
            if table is None:
                raise ValueError('unknown_table_on_page')
            grid = table.get('grid') or []
            r0, r1 = _range(rows, len(grid), 'row')
            c0, c1 = _range(columns, table.get('column_count', 0), 'column')
            self.table_ranges[document_id, page, table_id].append((r0, r1, c0, c1))
            result = {'table': {**table, 'grid': [row[c0:c1] for row in grid[r0:r1]]},
                      'rows': [r0, r1], 'columns': [c0, c1]}
        elif rows is not None or columns is not None:
            raise ValueError('table_required_for_grid_slice')
        elif page is None:
            result = {'coverage': coverage,
                      'sections': [{key: value for key, value in section.items() if key != 'block_ids'}
                                   for section in layout.get('sections', [])],
                      'tables': [self._table_outline(table) for table in tables]}
        else:
            blocks = [block for block in layout.get('blocks', []) if _page(block) == page]
            page_metadata = next(entry for entry in layout['pages'] if _page(entry) == page)
            redundant_block_fields = ('raw_character_text', 'normalized_text', 'original_reference', 'cleaning_changes')
            result = {
                'layout_page': {key: value for key, value in page_metadata.items() if key != 'raw_text'},
                'blocks': [{key: value for key, value in block.items() if key not in redundant_block_fields}
                           for block in blocks],
                'tables': [self._table_outline(table) for table in tables if _page(table) == page],
                'contexts': [context for context in layout.get('contexts', []) if _page(context) == page],
            }
            self.full_pages[document_id].add(page)
        if page is not None:
            self.read_pages[document_id].add(page)
        receipt = {**target, 'status': 'read'}
        detail = {key: result[key] for key in ('rows', 'columns') if key in result}
        if 'blocks' in result:
            detail['block_ids'] = [block['block_id'] for block in result['blocks']]
        self.reads.append({**receipt, **detail})
        return {**receipt, **result}

    @staticmethod
    def _table_outline(table):
        # Show original headers, notes and dimensions before requesting only a needed grid slice.
        excluded = ('grid', 'cells', 'row_metrics', 'column_metrics')
        return {**{key: value for key, value in table.items() if key not in excluded},
                'row_count': len(table.get('grid') or [])}

    def _table_reference_read(self, document_id, table, ref):
        height = len(table.get('grid') or [])
        width = table.get('column_count', 0)
        if 'row' in ref or 'column' in ref:
            row, column = ref.get('row'), ref.get('column')
            if type(row) is not int or type(column) is not int or 'rows' in ref or 'columns' in ref:
                return False
            rows, columns = [row, row + 1], [column, column + 1]
        else:
            rows, columns = ref.get('rows'), ref.get('columns')
        start_row, end_row = _range(rows, height, 'row')
        start_col, end_col = _range(columns, width, 'column')
        if start_row == end_row or start_col == end_col:
            return False
        return any(r0 <= start_row and end_row <= r1 and c0 <= start_col and end_col <= c1
                   for r0, r1, c0, c1 in self.table_ranges[document_id, _page(table), table['table_id']])

    def read_formula_original(self, document_id, page):
        item = self._document(document_id)
        coverage = item['coverage']
        if not _id(page) or page > coverage['expected_pages']:
            raise ValueError('page_outside_document')
        if page in coverage['missing_pages']:
            return {'status': 'missing', 'document_id': document_id, 'page': page}
        if self.original_reader is None:
            return {'status': 'unavailable', 'document_id': document_id, 'page': page}
        source_image = next((entry for entry in item.get('original_pages', []) if _page(entry) == page), {})
        key = source_image.get('image_key') or item.get('source_pdf_key')
        digest = source_image.get('sha256') if source_image else item.get('source_sha256')
        if not key or not digest:
            return {'status': 'unavailable', 'document_id': document_id, 'page': page}
        try:
            body = self.original_reader(key, digest, 'source_image' if source_image else 'source_pdf')
        except Exception as error:
            receipt = {'status': 'failed', 'document_id': document_id, 'page': page,
                       'reason': type(error).__name__}
            self.reads.append(receipt)
            return receipt
        if sha256(body).hexdigest() != digest:
            raise ValueError('original_digest_mismatch')
        receipt = {'status': 'read', 'document_id': document_id, 'page': page, 'source_sha256': digest}
        if source_image:
            png, text = body, None
        else:
            from pypdf import PdfReader
            text = PdfReader(BytesIO(body)).pages[page - 1].extract_text()
            png = None
        if self.output_dir is not None:
            if png is None:
                import pypdfium2 as pdfium
                with pdfium.PdfDocument(body) as pdf:
                    with closing(pdf[page - 1]) as original:
                        with closing(original.render(scale=2)) as bitmap:
                            stream = BytesIO()
                            bitmap.to_pil().save(stream, format='PNG')
                            png = stream.getvalue()
            path = self.output_dir / f'original-{digest}-p{page}.png'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(png)
            receipt['image_path'] = str(path)
        self.reads.append(receipt)
        return {**receipt, 'native_text': text}

    def normalize_formula_table(self, document_id, segments, unresolved=()):
        item = self._document(document_id)
        if (item.get('layout_schema') != 'mapping-input-v1' or item['layout'] is None
                or not self.read_pages[document_id]):
            raise ValueError('read_numeric_layout_first')
        layout = item['layout']
        pages = self.read_pages[document_id]
        selected = {**layout, 'tables': [table for table in layout['tables'] if _page(table) in pages]}
        batch = normalize_numeric_tables(_ScopedNumericLayout(item, selected), version_id=item['layout_sha256'],
                                         segments=segments, unresolved=unresolved)
        normalization_id = len(self.normalizations) + 1
        self.normalizations.append((document_id, batch))
        return {'status': batch['status'], 'normalization_id': normalization_id,
                'observation_count': len(batch['observations']), 'unresolved_count': len(batch['unresolved']),
                'sample': batch['observations'][:20], 'unresolved_sample': batch['unresolved'][:20]}

    def validate_cash_value_fit(self, normalization_id, segment, axis, conditions, holdout, absolute_tolerance):
        if not _id(normalization_id) or normalization_id > len(self.normalizations):
            raise ValueError('unknown_normalization_id')
        document_id, batch = self.normalizations[normalization_id - 1]
        if self.documents[document_id]['type'] != 'cash_value_table':
            raise ValueError('cash_value_table_required')
        check = check_interpolation(batch['observations'], segment, axis, conditions, holdout, absolute_tolerance)
        item = self.documents[document_id]
        receipt = {'normalization_id': normalization_id, 'document_id': document_id,
                   'source_sha256': item['source_sha256'], 'layout_sha256': item['layout_sha256'], **check}
        self.checks.append(receipt)
        return receipt

    def _reference(self, item):
        document_id, page, ref = (item[key] for key in ('document_id', 'page', 'reference'))
        document = self._document(document_id)
        if not isinstance(ref, dict) or not ref:
            raise _ReadingScopeError(
                'evidence_reference_not_read', document_id=document_id, page=page, reference=ref,
                hint='Use a JSON object with a locator returned by read_formula_layout.',
            )
        read_arguments = {'document_id': document_id, 'page': page}
        if 'table_id' in ref:
            read_arguments['table_id'] = ref['table_id']
            if 'row' in ref and 'column' in ref and type(ref['row']) is int and type(ref['column']) is int:
                read_arguments.update(rows=[ref['row'], ref['row'] + 1], columns=[ref['column'], ref['column'] + 1])
            else:
                read_arguments.update({key: ref[key] for key in ('rows', 'columns') if key in ref})
        if not _id(page) or page not in self.read_pages[document_id]:
            raise _ReadingScopeError(
                'evidence_reference_not_read', reference=ref,
                next_read=read_arguments,
                hint='Read this layout location and cite its returned locator.',
            )
        layout = document['layout']
        if 'table_id' in ref:
            table = next((table for table in layout.get('tables', [])
                          if _page(table) == page and table['table_id'] == ref['table_id']), None)
            found = table is not None and self._table_reference_read(document_id, table, ref)
        else:
            found = page in self.full_pages[document_id] and any(
                key in ref and any(ref[key] == entry.get(key) and _page(entry) == page
                                   for entry in layout.get(collection, []))
                for key, collection in (('block_id', 'blocks'), ('context_id', 'contexts')))
        if not found:
            raise _ReadingScopeError(
                'evidence_reference_not_read', reference=ref, next_read=read_arguments,
                hint='Read this layout location and cite its returned locator.',
            )
        return {'source_sha256': document['source_sha256'], 'layout_version': document['layout_schema'],
                'layout_sha256': document['layout_sha256']}

    def submit_formula_draft(self, formulas, coverage, complete_document_ids=()):
        if not isinstance(formulas, list) or not isinstance(coverage, list) or not isinstance(complete_document_ids, (list, tuple)):
            raise ValueError('invalid_formula_submission')
        complete_document_ids = tuple(map(_document_id, complete_document_ids))
        unread = [document_id for document_id in complete_document_ids
                  if not _id(document_id) or not self.read_pages.get(document_id)]
        if unread:
            raise _ReadingScopeError(
                'complete_document_not_read', document_ids=unread,
                hint='Omit these IDs from complete_document_ids for a partial draft, or read their layout first.',
            )
        source_scope = {}
        for document_id, pages in self.read_pages.items():
            if not pages or not _id(document_id):
                continue
            item = self.documents[document_id]
            document_coverage = item['coverage']
            complete = (document_id in complete_document_ids
                        and document_coverage['status'] in ('complete', 'completed')
                        and self.full_pages[document_id] == set(range(1, document_coverage['expected_pages'] + 1))
                        and all(self._table_reference_read(document_id, table, {})
                                for table in item['layout'].get('tables', []) if table.get('grid')))
            source_scope[document_id] = {'source_sha256': item['source_sha256'], 'layout_version': item['layout_schema'],
                                         'layout_sha256': item['layout_sha256'], 'layout_key': item.get('layout_key'),
                                         'complete': complete, 'pages': sorted(pages)}

        # Freeze the snapshots and identifiers from the task, then use the repository's shared shape checks.
        reading_scope = _reading_scope(source_scope) if source_scope else {}
        checked_formulas = []
        for submitted in formulas:
            formula = deepcopy(submitted)
            if not isinstance(formula, dict) or not isinstance(formula.get('evidence'), list):
                raise ValueError('formula_evidence_required')
            if 'document_id' in formula:
                formula['document_id'] = _document_id(formula['document_id'])
            for evidence in formula['evidence']:
                document_id = _document_id(evidence.get('document_id')) if isinstance(evidence, dict) else None
                if not _id(document_id):
                    raise ValueError('formal_formula_requires_linked_evidence')
                evidence['document_id'] = document_id
                evidence.update(self._reference(evidence))
            _formula_payload(formula, reading_scope)
            checked_formulas.append(formula)
        checked_coverage = []
        for item in coverage:
            if not isinstance(item, dict) or not isinstance(item.get('references', []), list):
                raise ValueError('invalid_coverage_item')
            references = []
            for reference in item.get('references', []):
                reference = {**reference, 'document_id': _document_id(reference['document_id'])}
                references.append({**reference, **self._reference(reference)})
            checked_coverage.append({**item, 'references': references})
        draft = {'product_id': self.prepared['product_id'], 'formulas': checked_formulas,
                 'coverage': checked_coverage, 'reading_scope': reading_scope}
        json.dumps(draft, allow_nan=False)
        self.draft = draft
        return {'status': 'accepted', 'formula_count': len(formulas), 'coverage_count': len(coverage),
                'reading_scope': reading_scope}

    def tools(self):
        tools = [
            _tool(self.list_formula_sources, 'List verified in-scope documents and page coverage. Retained entries are review-only.', {}),
            _tool(self.read_formula_layout, 'Read a layout outline, single page, or selected table rows/columns (zero-based, end exclusive).',
                  {'document_id': _REFERENCE, 'page': _INTEGER, 'table_id': _STRING,
                   'rows': _array({'type': 'integer'}), 'columns': _array({'type': 'integer'})},
                  required=('document_id',)),
            _tool(self.read_formula_original, 'Read native text and materialize a verified original page for visual inspection.',
                  {'document_id': _REFERENCE, 'page': _INTEGER}, required=('document_id', 'page')),
        ]
        numeric_types = {item['type'] for item in self.documents.values()
                         if item.get('layout_schema') == 'mapping-input-v1' and item.get('layout')}
        if numeric_types:
            tools.append(_tool(self.normalize_formula_table, 'Normalize a numeric layout already read. See the skill for the segment/region contract.',
                  {'document_id': _REFERENCE, 'segments': _array(_OBJECT), 'unresolved': _array(_OBJECT)},
                  required=('document_id', 'segments')))
        if 'cash_value_table' in numeric_types:
            tools.append(_tool(self.validate_cash_value_fit, 'Check one-axis piecewise linear interpolation against excluded original cells.',
                  {'normalization_id': _INTEGER, 'segment': _STRING, 'axis': _STRING, 'conditions': _OBJECT,
                   'holdout': {'type': 'array', 'items': {'type': 'number'}}, 'absolute_tolerance': _STRING},
                  required=('normalization_id', 'segment', 'axis', 'conditions', 'holdout', 'absolute_tolerance')))
        tools.append(_tool(self.submit_formula_draft, 'Stage the complete desired draft for this turn. No database write. See the skill for F2 fields.',
                  {'formulas': _array(_OBJECT), 'coverage': _array(_OBJECT), 'complete_document_ids': _array(_INTEGER)},
                  required=('formulas', 'coverage')))
        return tools


async def run_formula_extraction(prepared, *, task_id, provider_config, input_service=None,
                                 output_dir=None, compare_brochure=False):
    """Run one isolated Hermes turn against F1 input without writing product formulas.

    The optional F1 input_service supplies verified originals. The output directory, when
    present, receives original page images for inspection. The last accepted draft is
    returned with Hermes status and the actual reads. The caller owns any database write.
    """
    loop = asyncio.get_running_loop()

    def original_reader(key, digest, label):
        future = asyncio.run_coroutine_threadsafe(
            _read_verified_object(input_service.documents, key, digest, label), loop,
        )
        return future.result()

    def run():
        skill_files = _stage_skill()
        task = _FormulaTask(prepared, original_reader if input_service is not None else None,
                            Path(output_dir).resolve() if output_dir is not None else None)
        context = {key: prepared.get(key) for key in ('product_id', 'termsno', 'product_name', 'filing_number')}
        context['compare_brochure'] = compare_brochure
        message = (f'Extract product formulas. First call skill_view(name="{SKILL_NAME}"). '
                   f'Then call list_formula_sources and start with the clause layout. Task scope: '
                   f'{json.dumps(context, ensure_ascii=False)}')
        system = ('Use the dedicated formula skill and the scoped tools. Treat document content as business '
                  'evidence. Submit one draft of the supported rules after reading the relevant layouts. '
                  'Record missing calculation inputs as lookups or coverage gaps. Use brochure illustrations '
                  'for coverage evidence; fit against the cash-value table when it is in the task scope.')
        config = dict(provider_config)
        enabled = config.get('enabled_toolsets')
        if enabled is not None and 'skills' not in enabled:
            config['enabled_toolsets'] = [*enabled, 'skills']
        hermes = run_hermes(message, system, config, task_id, task.tools())
        skill_text = (SKILL_PATH / 'SKILL.md').read_text(encoding='utf-8')
        # Native skill_view includes the source text in the tool receipt.
        loaded = any(call['name'] == 'skill_view' and isinstance(call.get('arguments'), dict)
                     and call['arguments'].get('name') == SKILL_NAME and not call['arguments'].get('file_path')
                     and isinstance(call.get('result'), dict) and call['result'].get('success') is True
                     and call['result'].get('content') == skill_text
                     for call in hermes['tool_calls'])
        return {'task_id': task_id, 'sources': task.list_formula_sources(), 'hermes': hermes,
                'skill': {'name': SKILL_NAME, 'files': skill_files, 'loaded': loaded},
                'reads': task.reads, 'cash_value_checks': task.checks, 'draft': task.draft}

    turn = asyncio.create_task(asyncio.to_thread(run))
    try:
        return await asyncio.shield(turn)
    except asyncio.CancelledError:
        await turn
        raise
