"""Task-scoped external Codex formula extraction. Return a validated draft for the caller to save."""

import asyncio
from collections import defaultdict
from contextlib import closing
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
from threading import RLock
from time import monotonic

from ..association_layouts import _read_verified_object
from ..product_formulas import _formula_payload, _id, _reading_scope
from .artifacts import _range
from .formula_fitting import check_interpolation
from ..codex_session import run_external
from .numeric_tables import normalize_numeric_tables
from .numeric_table_model import iter_observations, observation_count
from itertools import islice


SKILL_NAME = 'insurance-formula-extraction'
SKILL_PATH = Path(__file__).with_name('skills') / SKILL_NAME
_INTEGER = {'type': 'integer', 'minimum': 1}
_OBJECT = {'type': 'object'}
_STRING = {'type': 'string'}
_REFERENCE = {'anyOf': [_INTEGER, _STRING]}
_CASH_BUDGET = {'max_iterations': 160, 'run_budget_seconds': 1200}
_CATALOG_TABLES = 8
_GRID_CELLS = 200
_GRID_BYTES = 8000
_CASH_TABLE_FIELDS = (
    'table_id', 'page', 'page_number', 'bbox', 'row_count', 'column_count', 'structure_status',
    'continuation_of', 'continuation_status', 'continuation_candidates', 'empty_cell_inference',
)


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
                if handler.__self__.deadline is not None and monotonic() >= handler.__self__.deadline:
                    raise ValueError('wall_clock_budget_exhausted')
                if 'document_id' in arguments:
                    arguments = {**arguments, 'document_id': _document_id(arguments['document_id'])}
                result = handler(**arguments)
            except _ReadingScopeError as error:
                result = {'status': 'failed', 'reason': str(error), **error.details}
            except (ValueError, KeyError, TypeError, IndexError) as error:
                result = {'status': 'failed', 'reason': str(error)}
            handler.__self__.record_progress(handler.__name__, arguments, result)
            return result

    return {'schema': {'name': handler.__name__, 'description': description, 'parameters': {
        'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False,
    }}, 'handler': call}


def _bind_missing_inputs(definition, review_status):
    """Bind caller-declared branch gaps to the same edges resolved by formula_tree."""
    dependencies = definition.get('dependencies', [])
    if 'missing_inputs' not in definition:
        if (definition.get('result_key') and review_status == 'needs_review'
                and isinstance(dependencies, list)
                and not any(isinstance(edge, dict) and edge.get('kind') == 'missing'
                            for edge in dependencies)):
            raise _ReadingScopeError(
                'missing_inputs_inventory_required',
                hint='Supply definition.missing_inputs with {name, branch} for each missing rule or required table. '
                     'Declare policy values such as premium as policy_input dependencies. '
                     'Use [] for review concerning interpretation only, or dependencies already linked by formula.',
            )
        return
    gaps = definition['missing_inputs']
    if not isinstance(gaps, list) or not isinstance(dependencies, list):
        raise ValueError('invalid_missing_inputs_inventory')
    for gap in gaps:
        if not isinstance(gap, dict) or not all(
            isinstance(gap.get(key), str) and gap[key].strip() for key in ('name', 'branch')
        ):
            raise ValueError('missing_input_requires_name_and_branch')
        edge = {'kind': 'missing', 'name': gap['name'], 'branch': gap['branch']}
        generic_edge = {'kind': 'missing', 'name': gap['name']}
        if generic_edge in dependencies:
            dependencies.remove(generic_edge)
        if edge not in dependencies:
            dependencies.append(edge)
    if gaps and review_status != 'needs_review':
        raise ValueError('missing_input_requires_review')
    definition['dependencies'] = dependencies


def _page(item):
    return item.get('page', item.get('page_number'))


def _stage_skill():
    if not (SKILL_PATH / 'SKILL.md').is_file():
        raise ValueError('formula_skill_missing')
    files = {path.relative_to(SKILL_PATH).as_posix(): sha256(path.read_bytes()).hexdigest()
             for path in sorted(SKILL_PATH.rglob('*.md'))}
    return files, (SKILL_PATH / 'SKILL.md').read_text(encoding='utf-8')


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
    def __init__(self, prepared, original_reader, output_dir, task_id):
        self.lock = RLock()
        self.prepared = prepared
        self.documents = {item['document_id']: item for item in prepared['documents']}
        self.documents.update({f"retained:{item['type']}:{item['attachment_id']}": item
                               for item in prepared.get('retained_attachments', [])})
        self.published_document_ids = {artifact['source']['document_id']
                                       for artifact in prepared.get('published_numeric', {}).values()}
        self.read_pages = defaultdict(set)
        self.full_pages = defaultdict(set)
        self.table_ranges = defaultdict(list)
        self.reads = []
        self.normalizations = []
        self.published_batches = {}
        self.published_dependencies = {}
        self.checks = []
        self.deadline = None
        self.draft = None
        self.original_reader = original_reader
        self.output_dir = output_dir
        self.task_id = task_id
        self.started = monotonic()
        self.has_cash = any(item['type'] == 'cash_value_table' and item.get('layout')
                            for item in self.documents.values())
        self.progress_path = output_dir / 'progress.jsonl' if output_dir is not None and self.has_cash else None
        if self.progress_path is not None:
            output_dir.mkdir(parents=True, exist_ok=True)

    def record_progress(self, operation, arguments=None, result=None):
        if self.progress_path is None:
            return
        identifiers = ('document_id', 'page', 'table_id', 'rows', 'columns', 'table_offset',
                       'normalization_id', 'fit_id', 'next_read', 'next_reads', 'observation_count',
                       'unresolved_count', 'formula_count', 'coverage_count', 'reason', 'status')
        event = {'task_id': self.task_id, 'operation': operation,
                 'elapsed_seconds': round(monotonic() - self.started, 3),
                 'target': {key: value for key, value in (arguments or {}).items() if key in identifiers},
                 **{key: value for key, value in (result or {}).items() if key in identifiers}}
        with self.progress_path.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n')

    def progress(self):
        progress = {}
        for document_id, item in self.documents.items():
            if item['type'] != 'cash_value_table':
                continue
            coverage = item['coverage']
            tables = (item['layout'] or {}).get('tables', [])
            unread_tables = [table['table_id'] for table in tables
                             if not table.get('grid') or not self._table_reference_read(document_id, table, {})]
            progress[document_id] = {
                'pages_read': sorted(self.read_pages[document_id]),
                'pages_unread': sorted(set(coverage['readable_pages']) - self.read_pages[document_id]),
                'pages_without_context_read': sorted(set(coverage['readable_pages']) - self.full_pages[document_id]),
                'missing_pages': coverage.get('missing_pages', []),
                'unreadable_pages': coverage.get('unreadable_pages', []),
                'table_count': len(tables),
                'table_reads': sum(len(ranges) for key, ranges in self.table_ranges.items() if key[0] == document_id),
                'tables_partial_or_unread': unread_tables,
            }
        return progress

    def _document(self, document_id):
        if not (_id(document_id) or isinstance(document_id, str)) or document_id not in self.documents:
            raise ValueError('document_outside_formula_scope')
        item = self.documents[document_id]
        if item['type'] == 'rate_table' and document_id not in self.published_document_ids:
            raise ValueError('published_rate_table_required')
        return item

    def _physical_document(self, document_id):
        item = self._document(document_id)
        if item['type'] == 'rate_table':
            raise ValueError('rate_table_requires_published_read')
        return item

    def list_formula_sources(self):
        fields = ('type', 'attachment_id', 'source_kind', 'source_sha256', 'layout_schema',
                  'layout_key', 'layout_sha256', 'document_version_id', 'coverage', 'reason')
        return {'status': 'available', 'product_id': self.prepared['product_id'],
                'missing_document_types': self.prepared.get('missing_document_types', []),
                'documents': [{'document_id': document_id, 'review_only': isinstance(document_id, str),
                               **{field: item[field] for field in fields if field in item}}
                              for document_id, item in self.documents.items()]}

    def read_formula_layout(self, document_id, page=None, table_id=None, rows=None, columns=None, table_offset=0):
        item = self._physical_document(document_id)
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
        cash = item['type'] == 'cash_value_table'
        if type(table_offset) is not int or table_offset < 0 or (table_offset and (not cash or table_id)):
            raise ValueError('invalid_table_offset')
        if table_id is not None:
            if page is None:
                raise ValueError('table_page_required')
            table = next((table for table in tables if table_id == table['table_id'] and _page(table) == page), None)
            if table is None:
                raise ValueError('unknown_table_on_page')
            grid = table.get('grid') or []
            r0, r1 = _range(rows, len(grid), 'row')
            c0, c1 = _range(columns, table.get('column_count', 0), 'column')
            result = {}
            if cash:
                r1, c1, result['next_reads'] = self._grid_chunk(target, grid, r0, r1, c0, c1)
            self.table_ranges[document_id, page, table_id].append((r0, r1, c0, c1))
            outline = self._table_outline(table, compact=True) if cash else table
            if cash:
                for axis, start, end in (('x_edges', c0, c1), ('y_edges', r0, r1)):
                    if axis in table:
                        outline[axis] = table[axis][start:end + 1]
            result.update(table={**outline, 'grid': [row[c0:c1] for row in grid[r0:r1]]},
                          rows=[r0, r1], columns=[c0, c1])
        elif rows is not None or columns is not None:
            raise ValueError('table_required_for_grid_slice')
        elif page is None:
            result = {'coverage': coverage,
                      'sections': [{key: value for key, value in section.items() if key != 'block_ids'}
                                   for section in layout.get('sections', [])],
                      **self._catalog(target, tables, table_offset, cash)}
        else:
            blocks = [block for block in layout.get('blocks', []) if _page(block) == page]
            page_metadata = next(entry for entry in layout['pages'] if _page(entry) == page)
            redundant_block_fields = ('raw_character_text', 'normalized_text', 'original_reference', 'cleaning_changes')
            result = {
                'layout_page': {key: value for key, value in page_metadata.items() if key != 'raw_text'},
                'blocks': [{key: value for key, value in block.items() if key not in redundant_block_fields}
                           for block in blocks],
                **self._catalog(target, [table for table in tables if _page(table) == page],
                                table_offset, cash),
                'contexts': [context for context in layout.get('contexts', []) if _page(context) == page],
            }
            self.full_pages[document_id].add(page)
        if page is not None:
            self.read_pages[document_id].add(page)
        receipt = {**target, 'status': 'read'}
        detail = {key: result[key] for key in ('rows', 'columns', 'table_offset', 'next_reads') if key in result}
        if 'blocks' in result:
            detail['block_ids'] = [block['block_id'] for block in result['blocks']]
        self.reads.append({**receipt, **detail})
        return {**receipt, **result}

    def _catalog(self, target, tables, offset, cash):
        if not cash:
            return {'tables': [self._table_outline(table) for table in tables]}
        if offset and offset >= len(tables):
            raise ValueError('table_offset_outside_catalog')
        end = offset + _CATALOG_TABLES
        args = {key: target[key] for key in ('document_id', 'page') if target[key] is not None}
        return {'tables': [self._table_outline(table, compact=True) for table in tables[offset:end]],
                'table_offset': offset, 'table_count': len(tables),
                'next_reads': [{**args, 'table_offset': end}] if end < len(tables) else []}

    @staticmethod
    def _grid_chunk(target, grid, r0, r1, c0, c1):
        width = min(c1 - c0, _GRID_CELLS)
        if not width or r1 == r0:
            return r1, c1, []
        end_col = c0 + width
        end_row = min(r1, r0 + _GRID_CELLS // width)
        while len(json.dumps([row[c0:end_col] for row in grid[r0:end_row]],
                             ensure_ascii=False).encode('utf-8')) > _GRID_BYTES:
            if end_row - r0 > 1:
                end_row = r0 + (end_row - r0) // 2
            elif end_col - c0 > 1:
                end_col = c0 + (end_col - c0) // 2
            else:
                break
        args = {key: target[key] for key in ('document_id', 'page', 'table_id')}
        next_reads = []
        if end_col < c1:
            next_reads.append({**args, 'rows': [r0, end_row], 'columns': [end_col, c1]})
        if end_row < r1:
            next_reads.append({**args, 'rows': [end_row, r1], 'columns': [c0, c1]})
        return end_row, end_col, next_reads

    @staticmethod
    def _table_outline(table, *, compact=False):
        if compact:
            return {**{key: table[key] for key in _CASH_TABLE_FIELDS if key in table},
                    'row_count': len(table.get('grid') or []) or table.get('row_count', 0)}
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
        ranges = [(max(r0, start_row), min(r1, end_row), c0, c1)
                  for r0, r1, c0, c1 in self.table_ranges[document_id, _page(table), table['table_id']]
                  if r0 < end_row and r1 > start_row and c0 < end_col and c1 > start_col]
        if start_row + 1 == end_row and start_col + 1 == end_col:
            return bool(ranges)
        boundaries = sorted({start_row, end_row, *(row for r0, r1, _, _ in ranges for row in (r0, r1))})
        for top, bottom in zip(boundaries, boundaries[1:]):
            right = start_col
            for c0, c1 in sorted((c0, c1) for r0, r1, c0, c1 in ranges if r0 <= top and bottom <= r1):
                if c0 > right:
                    break
                right = max(right, c1)
            if right < end_col:
                return False
        return True

    def read_formula_original(self, document_id, page):
        item = self._physical_document(document_id)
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
        if document_id in self.published_document_ids:
            raise ValueError('use_published_numeric_table')
        if item['type'] == 'rate_table':
            raise ValueError('rate_table_is_read_only')
        if (item.get('layout_schema') != 'mapping-input-v1' or item['layout'] is None
                or not self.read_pages[document_id]):
            raise ValueError('read_numeric_layout_first')
        layout = item['layout']
        batch = normalize_numeric_tables(_ScopedNumericLayout(item, layout), version_id=item['layout_sha256'],
                                         segments=segments, unresolved=unresolved)
        checked = set()
        for observation in iter_observations(batch):
            sources = [observation['source'], *observation['axis_sources'].values()]
            sources.extend(source['covered_cell'] for source in list(sources) if source and 'covered_cell' in source)
            for source in sources:
                if source is None:
                    continue
                key = (source['page'], source['table_id'], source['row'], source['column'])
                if key not in checked:
                    self._reference({'document_id': document_id, 'page': source['page'], 'reference': source})
                    checked.add(key)
        bindings = [*segments, *unresolved, *(region for segment in segments for region in segment['regions'])]
        for binding in bindings:
            for ref in binding.get('evidence', []):
                if 'context_id' in ref or 'table_id' in ref:
                    self._reference({'document_id': document_id, 'page': ref['page'], 'reference': ref})
        normalization_id = len(self.normalizations) + 1
        self.normalizations.append((document_id, batch, None))
        return {'status': batch['status'], 'normalization_id': normalization_id,
                'observation_count': observation_count(batch), 'unresolved_count': len(batch['unresolved']),
                'sample': list(islice(iter_observations(batch), 5)), 'unresolved_sample': batch['unresolved'][:5]}

    def read_published_numeric_table(self, artifact_id, segment, offset=0):
        """Read a page of a caller-authorized business segment."""
        artifact = self.prepared.get('published_numeric', {}).get(artifact_id)
        if artifact is None:
            raise ValueError('numeric_artifact_outside_task')
        if type(offset) is not int or offset < 0:
            raise ValueError('invalid_observation_offset')
        batch = artifact['result']
        scope = next((item for item in batch['segments'] if item['id'] == segment), None)
        if scope is None:
            raise ValueError('unknown_numeric_segment')
        key = (artifact_id, segment)
        normalization_id = self.published_batches.get(key)
        if normalization_id is None:
            normalization_id = len(self.normalizations) + 1
            self.normalizations.append((artifact['source']['document_id'], batch, segment))
            self.published_batches[key] = normalization_id
            self.published_dependencies[normalization_id] = {
                **{key: artifact['source'][key] for key in ('document_id', 'source_sha256', 'layout_version',
                                                            'layout_sha256', 'layout_revision_id', 'payload_sha256')},
                'artifact_id': artifact_id, 'segment': segment,
            }
        page_observations = list(iter_observations(batch, segment, offset=offset, limit=20))
        document_id = artifact['source']['document_id']
        if self.documents[document_id]['type'] == 'rate_table':
            for observation in page_observations:
                source = observation['source']
                page, table_id, row, column = (source[key] for key in ('page', 'table_id', 'row', 'column'))
                self.read_pages[document_id].add(page)
                self.table_ranges[document_id, page, table_id].append((row, row + 1, column, column + 1))
        return {'normalization_id': normalization_id, 'segment': scope,
                'observation_count': observation_count(batch, segment), 'observations': page_observations}

    def validate_cash_value_fit(self, normalization_id, segment, axis, conditions, holdout, absolute_tolerance,
                                additional_normalization_ids=()):
        ids = [normalization_id, *additional_normalization_ids]
        if any(not _id(item) or item > len(self.normalizations) for item in ids):
            raise ValueError('unknown_normalization_id')
        if len(set(ids)) != len(ids):
            raise ValueError('duplicate_normalization_id')
        document_id = self.normalizations[normalization_id - 1][0]
        batches = []
        for item in ids:
            other_document, batch, selected = self.normalizations[item - 1]
            if other_document != document_id:
                raise ValueError('normalizations_require_same_document')
            batches.append((batch, selected))
        if self.documents[document_id]['type'] != 'cash_value_table':
            raise ValueError('cash_value_table_required')
        # The fitter handles unknown fixed dimensions as unresolved source points.
        # A strict cell-query filter would hide those rows rather than reject them.
        observations = (row for batch, selected in batches for row in iter_observations(batch, selected))
        check = check_interpolation(observations, segment, axis, conditions, holdout, absolute_tolerance)
        item = self.documents[document_id]
        receipt = {'fit_id': len(self.checks) + 1, 'normalization_id': normalization_id,
                   'normalization_ids': ids, 'document_id': document_id,
                   'source_sha256': item['source_sha256'], 'layout_sha256': item['layout_sha256'], **check}
        self.checks.append(receipt)
        return receipt

    def _reference(self, item):
        missing = [field for field in ('document_id', 'page', 'reference') if field not in item]
        if missing:
            raise _ReadingScopeError('evidence_reference_fields_required', missing_fields=missing,
                                     hint='Include document_id, page and reference in every evidence locator.')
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
            return self._unread_reference(document, ref, read_arguments)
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
            return self._unread_reference(document, ref, read_arguments)
        return {'source_sha256': document['source_sha256'], 'layout_version': document['layout_schema'],
                'layout_sha256': document['layout_sha256']}

    @staticmethod
    def _unread_reference(document, reference, read_arguments):
        if document['type'] == 'rate_table':
            raise _ReadingScopeError('evidence_reference_not_read', reference=reference, **read_arguments,
                                     hint='Read the applicable published rate segment and cite an observed source cell.')
        raise _ReadingScopeError(
            'evidence_reference_not_read', reference=reference, next_read=read_arguments,
            hint='Read this layout location and cite its returned locator.',
        )

    def _cites_published_segment(self, normalization_id, evidence):
        document_id, batch, selected = self.normalizations[normalization_id - 1]
        for citation in evidence:
            ref = citation['reference']
            if citation['document_id'] != document_id or 'table_id' not in ref:
                continue
            rows = (ref['row'], ref['row'] + 1) if 'row' in ref else ref.get('rows')
            columns = (ref['column'], ref['column'] + 1) if 'column' in ref else ref.get('columns')
            if any(source['page'] == citation['page'] and source['table_id'] == ref['table_id']
                   and (rows is None or rows[0] <= source['row'] < rows[1])
                   and (columns is None or columns[0] <= source['column'] < columns[1])
                   for source in (row['source'] for row in iter_observations(batch, selected))):
                return True
        return False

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
                if self._document(formula['document_id'])['type'] == 'rate_table':
                    raise ValueError('rate_table_formula_outside_scope')
            for evidence in formula['evidence']:
                document_id = _document_id(evidence.get('document_id')) if isinstance(evidence, dict) else None
                if not _id(document_id):
                    raise ValueError('formal_formula_requires_linked_evidence')
                evidence['document_id'] = document_id
                evidence.update(self._reference(evidence))
            fit_ids = formula.pop('cash_value_fit_ids', [])
            definition = formula.get('definition')
            if isinstance(definition, dict):
                _bind_missing_inputs(definition, formula.get('review_status'))
                definition.pop('cash_value_checks', None)
                nested_ids = definition.pop('cash_value_fit_ids', fit_ids)
                if fit_ids != [] and nested_ids != fit_ids:
                    raise ValueError('conflicting_cash_value_fit_ids')
                fit_ids = nested_ids
            if (not isinstance(fit_ids, list)
                    or any(not _id(fit_id) or fit_id > len(self.checks) for fit_id in fit_ids)):
                raise ValueError('unknown_cash_value_fit_id')
            if fit_ids:
                checks = [self.checks[fit_id - 1] for fit_id in dict.fromkeys(fit_ids)]
                supporting_documents = {ref['document_id'] for ref in formula['evidence']}
                if any(check['document_id'] not in supporting_documents for check in checks):
                    raise ValueError('cash_value_fit_evidence_required')
                if isinstance(definition, dict):
                    definition['cash_value_checks'] = deepcopy(checks)
            id_containers = [formula]
            if isinstance(definition, dict):
                definition.pop('numeric_artifacts', None)
                id_containers.append(definition)
                lookups = definition.get('lookups')
                if isinstance(lookups, list):
                    id_containers.extend(item for item in lookups if isinstance(item, dict))
            consumed = []
            for container in id_containers:
                if container is not formula and container is not definition:
                    container.pop('numeric_artifacts', None)
                declared_ids = container.pop('numeric_normalization_ids', [])
                if not isinstance(declared_ids, list) or any(
                    not _id(value) or value not in self.published_dependencies for value in declared_ids
                ):
                    raise ValueError('unknown_published_normalization_id')
                consumed.extend(declared_ids)
                if declared_ids and container is not formula and container is not definition:
                    container['numeric_artifacts'] = [
                        deepcopy(self.published_dependencies[value]) for value in dict.fromkeys(declared_ids)
                    ]
            for fit_id in fit_ids:
                consumed.extend(value for value in self.checks[fit_id - 1]['normalization_ids']
                                if value in self.published_dependencies)
            dependencies = dict.fromkeys(consumed)
            refs = [self.published_dependencies[value] for value in dependencies]
            support = {ref['document_id'] for ref in formula['evidence']}
            rate_evidence = {document_id for document_id in support
                             if self.documents[document_id]['type'] == 'rate_table'}
            if not rate_evidence <= {ref['document_id'] for ref in refs}:
                raise ValueError('rate_table_artifact_reference_required')
            if refs:
                for normalization_id, ref in zip(dependencies, refs):
                    if not self._cites_published_segment(normalization_id, formula['evidence']):
                        raise _ReadingScopeError(
                            'numeric_artifact_evidence_required', normalization_id=normalization_id,
                            artifact_id=ref['artifact_id'], segment=ref['segment'],
                            hint='Cite an observed source cell or range from this published segment.',
                        )
                if not isinstance(definition, dict):
                    raise ValueError('A versioned formula definition is required')
                definition['numeric_artifacts'] = deepcopy(refs)
            _formula_payload(formula, reading_scope)
            checked_formulas.append(formula)
        checked_coverage = []
        for item in coverage:
            if not isinstance(item, dict) or not isinstance(item.get('references', []), list):
                raise ValueError('invalid_coverage_item')
            references = []
            for reference in item.get('references', []):
                if not isinstance(reference, dict) or 'document_id' not in reference:
                    raise ValueError('coverage_reference_document_id_required')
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
                   'rows': _array({'type': 'integer'}), 'columns': _array({'type': 'integer'}),
                   'table_offset': {'type': 'integer', 'minimum': 0}},
                  required=('document_id',)),
            _tool(self.read_formula_original, 'Read native text and materialize a verified original page for visual inspection.',
                  {'document_id': _REFERENCE, 'page': _INTEGER}, required=('document_id', 'page')),
        ]
        numeric_types = {item['type'] for item in self.documents.values()
                         if item['type'] != 'rate_table' and item.get('layout_schema') == 'mapping-input-v1'
                         and item.get('layout')}
        if numeric_types:
            tools.append(_tool(self.normalize_formula_table, 'Normalize a numeric layout already read. See the skill for the segment/region contract.',
                  {'document_id': _REFERENCE, 'segments': _array(_OBJECT), 'unresolved': _array(_OBJECT)},
                  required=('document_id', 'segments')))
        published = self.prepared.get('published_numeric', {})
        if published:
            tools.append(_tool(self.read_published_numeric_table,
                  'Read a verified numeric segment. Use its normalization_id for fit or numeric_normalization_ids in the draft.',
                  {'artifact_id': _INTEGER, 'segment': _STRING, 'offset': _INTEGER},
                  required=('artifact_id', 'segment')))
        if 'cash_value_table' in numeric_types:
            tools.append(_tool(self.validate_cash_value_fit, 'Check one-axis piecewise linear interpolation against excluded original cells.',
                  {'normalization_id': _INTEGER, 'segment': _STRING, 'axis': _STRING, 'conditions': _OBJECT,
                   'holdout': _array({'anyOf': [{'type': 'number'}, _STRING]}), 'absolute_tolerance': _STRING,
                   'additional_normalization_ids': _array(_INTEGER)},
                  required=('normalization_id', 'segment', 'axis', 'conditions', 'holdout', 'absolute_tolerance')))
        tools.append(_tool(self.submit_formula_draft, 'Stage the draft using the skill fields. For reviewed results declare missing_inputs with name and affected branch. Put cash_value_fit_ids next to evidence and definition to attach tool-verified checks.',
                  {'formulas': _array(_OBJECT), 'coverage': _array(_OBJECT), 'complete_document_ids': _array(_INTEGER)},
                  required=('formulas', 'coverage')))
        return tools


async def run_formula_extraction(prepared, *, task_id, session_config, input_service=None,
                                 output_dir=None, compare_brochure=False, task_goal=None):
    """Run one isolated external Codex turn against F1 input without writing product formulas.

    The optional F1 input_service supplies verified originals. The output directory, when
    present, receives original page images for inspection. The last accepted draft is
    returned with external Codex status and the actual reads. The caller owns any database write.
    """
    loop = asyncio.get_running_loop()

    def original_reader(key, digest, label):
        future = asyncio.run_coroutine_threadsafe(
            _read_verified_object(input_service.documents, key, digest, label), loop,
        )
        return future.result()

    def run():
        skill_files, skill_text = _stage_skill()
        task = _FormulaTask(prepared, original_reader if input_service is not None else None,
                            Path(output_dir).resolve() if output_dir is not None else None, task_id)
        context = {key: prepared.get(key) for key in ('product_id', 'termsno', 'product_name', 'filing_number')}
        context['compare_brochure'] = compare_brochure
        if prepared.get('published_numeric'):
            context['numeric_artifacts'] = [
                {'artifact_id': key, 'document_id': item['source']['document_id'],
                 'segments': [segment['id'] for segment in item['result']['segments']]}
                for key, item in prepared['published_numeric'].items()
            ]
        if task_goal:
            context['task_goal'] = task_goal
        if task.has_cash:
            context['cash_value_scope'] = 'Scan the relevant cash-value conditions and tables in bounded batches.'
        first_layout = ('the clause layout' if any(item['type'] == 'clause' and item.get('layout')
                                                   for item in task.documents.values()) else 'the relevant layout')
        message = (f'Extract product formulas. First call skill_view(name="{SKILL_NAME}"). '
                   f'Then call list_formula_sources and start with {first_layout}. Task scope: '
                   f'{json.dumps(context, ensure_ascii=False)}')
        system = ('Use the dedicated formula skill and the scoped tools. Treat document content as business '
                  'evidence. Inventory the actual product benefits and their monetary formulas before drafting. '
                  'Combine branches for the same benefit and keep intermediate inputs and amount-changing '
                  'conditions with that benefit. Leave general claims and policy administration in the source '
                  'unless the task explicitly includes those calculations. For clause formulas, derive each branch '
                  'from an explicit contract provision or its direct cross-reference. Use policy_input for known '
                  'requirements such as actual premium. Reserve needs_review for material gaps in the rule or '
                  'its required evidence. Read rate tables through the published numeric tool as supporting '
                  'evidence. Use brochure illustrations for coverage evidence and test cash-value fits against '
                  'the original table when in scope.')
        config = dict(session_config)
        if task.has_cash:
            for key, value in _CASH_BUDGET.items():
                config.setdefault(key, value)
        for key in _CASH_BUDGET.keys() & config.keys():
            value = config[key]
            if (type(value) not in (int, float) or value <= 0 or type(value) is float and not isfinite(value)
                    or key == 'max_iterations' and type(value) is not int):
                raise ValueError(f'invalid_formula_{key}')
        budget = {key: config[key] for key in _CASH_BUDGET if key in config}
        if budget:
            context_budget = json.dumps(budget)
            message += f' Turn budget: {context_budget}. Reserve time to submit reviewed results and remaining gaps.'
        if 'run_budget_seconds' in budget:
            task.deadline = monotonic() + budget['run_budget_seconds']
        task.record_progress('turn_started', result={'status': 'running'})
        def view(arguments):
            path = arguments.get('file_path') or 'SKILL.md'
            if arguments.get('name') != SKILL_NAME or path not in skill_files:
                return {'status': 'failed', 'reason': 'unknown_skill_file'}
            return {'success': True, 'content': (SKILL_PATH / path).read_text(encoding='utf-8')}

        skill = {'schema': {'name': 'skill_view', 'description': 'Read local formula instructions',
                            'parameters': {'type': 'object', 'required': ['name'], 'properties': {
                                'name': {'const': SKILL_NAME}, 'file_path': {'enum': sorted(skill_files)}}}},
                 'handler': view}
        external = run_external(message, system, config, task_id, [skill, *task.tools()])
        native_reason = external.get('turn', {}).get('turn_exit_reason')
        budget_exit = None
        if task.deadline is not None and monotonic() >= task.deadline:
            budget_exit = 'wall_clock_budget_exhausted'
        elif isinstance(native_reason, str) and native_reason.startswith('max_iterations_reached'):
            budget_exit = 'iteration_budget_exhausted'
        task.record_progress('turn_finished', result={'status': external['status'], 'reason': budget_exit or native_reason})
        # Native skill_view includes the source text in the tool receipt.
        loaded = any(call['name'] == 'skill_view' and isinstance(call.get('arguments'), dict)
                     and call['arguments'].get('name') == SKILL_NAME and not call['arguments'].get('file_path')
                     and isinstance(call.get('result'), dict) and call['result'].get('success') is True
                     and call['result'].get('content') == skill_text
                     for call in external['tool_calls'])
        return {'task_id': task_id, 'sources': task.list_formula_sources(), 'external': external,
                'skill': {'name': SKILL_NAME, 'files': skill_files, 'loaded': loaded},
                'reads': task.reads, 'cash_value_checks': task.checks, 'draft': task.draft,
                'budget': {**budget, 'elapsed_seconds': round(monotonic() - task.started, 3), 'exit_reason': budget_exit},
                'cash_value_progress': task.progress(),
                'progress_path': str(task.progress_path) if task.progress_path else None}

    turn = asyncio.create_task(asyncio.to_thread(run))
    try:
        return await asyncio.shield(turn)
    except asyncio.CancelledError:
        await turn
        raise
