"""Assemble a local numeric-table task for the upstream external Codex loop."""

import json
from uuid import uuid4

from .artifacts import TaskArtifacts, _json_bytes, _local_path, _write_bytes
from ..codex_session import run_external
from .numeric_tables import normalize_numeric_tables
from .numeric_table_model import observation_count, observation_statuses, require_numeric_v2


def _error(exc):
    return {'type': type(exc).__name__, 'message': str(exc)}


def _tool(name, description, handler, properties, required=()):
    def execute(arguments):
        try:
            return handler(**arguments)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return {'error': _error(exc)}

    return {
        'schema': {
            'name': name, 'description': description,
            'parameters': {
                'type': 'object', 'properties': properties, 'required': list(required),
                'additionalProperties': False,
            },
        },
        'handler': execute,
    }


def _parameter(kind, description, **details):
    return {'type': kind, 'description': description, **details}


_VERSION = _parameter('string', 'Layout version ID. Defaults to current where optional.')
_PAGE = _parameter('integer', 'One-based PDF page number.', minimum=1)
_TABLE = _parameter('string', 'Physical table ID from the layout.')
_BOX = _parameter('array', 'PDF points [x0, top, x1, bottom].', items={'type': 'number'},
                  minItems=4, maxItems=4)
_RANGE = _parameter('array', 'Zero-based half-open interval [start, end].',
                    items={'type': 'integer', 'minimum': 0}, minItems=2, maxItems=2)
_EVIDENCE = _parameter(
    'array', 'Original evidence references. Each needs page and may include bbox, table_id, '
    'context_id or source_sha256.', items={'type': 'object'},
)


def _task_tools(artifacts, submitted):
    conversions = {}

    def describe(version_id=None, page=None):
        version = artifacts.read_version(version_id)
        layout = artifacts.read_layout(version['version_id'])
        if page is not None:
            artifacts._page_box(page)
        table_fields = ('table_id', 'page', 'bbox', 'row_count', 'column_count', 'structure_status',
                        'continuation_of', 'continuation_status', 'continuation_candidates', 'context_ids')
        tables = [
            {field: table[field] for field in table_fields if field in table}
            for table in layout['tables'] if page is None or table['page'] == page
        ]
        return {
            'version_id': version['version_id'], 'base_version_id': artifacts.base_version_id,
            'parent_version_id': version['parent_version_id'], 'source_sha256': artifacts.source_sha256,
            'schema': layout['schema'], 'document_type': layout.get('document_type'),
            'page_count': len(artifacts._page_boxes), 'tables': tables,
            'contexts': [
                context for context in layout['contexts'] if context['page'] == page
            ] if page is not None else [],
        }

    def revise(changes, evidence, parent_version_id=None):
        version_id = artifacts.write_revision(changes, evidence=evidence, parent_version_id=parent_version_id)
        version = artifacts.read_version(version_id)
        return {key: version[key] for key in (
            'version_id', 'parent_version_id', 'base_version_id', 'changed_regions', 'evidence',
        )}

    def convert(version_id, segments, unresolved=()):
        result = normalize_numeric_tables(artifacts, version_id=version_id, segments=segments, unresolved=unresolved)
        conversion_id = uuid4().hex
        conversions[conversion_id] = result
        counts = dict(observation_statuses(result))
        return {
            'conversion_id': conversion_id, 'version_id': version_id, 'status': result['status'],
            'observation_count': observation_count(result), 'observation_statuses': counts,
            'unresolved_count': len(result['unresolved']),
            'unresolved_preview': result['unresolved'][:5],
        }

    def submit(conversion_id, evidence=()):
        if not isinstance(conversion_id, str) or conversion_id not in conversions:
            raise ValueError('unknown_conversion_id')
        result = conversions[conversion_id]
        envelope = artifacts.write_result(result, version_id=result['version_id'], evidence=evidence)
        submitted.append(conversion_id)
        return {
            'conversion_id': conversion_id, 'status': result['status'],
            'version_id': envelope['version_id'], 'source_sha256': envelope['source_sha256'],
            'artifact': 'result.json',
        }

    return [
        _tool('describe_numeric_layout', 'List physical tables without grids. Supply a page for its context '
              'text, coordinates and relations. Works on a saved revision.', describe,
              {'version_id': _VERSION, 'page': _PAGE}),
        _tool('read_numeric_table', 'Read a physical grid or slice from a layout version. Cells are '
              '[text, rowspan, colspan], -1 for covered, or null for missing.', artifacts.read_table,
              {'table_id': _TABLE, 'version_id': _VERSION, 'rows': _RANGE, 'columns': _RANGE}, ('table_id',)),
        _tool('read_numeric_pdf_region', 'Read original page text and absolute word boxes, optionally clipped.',
              artifacts.read_region, {'page': _PAGE, 'bbox': _BOX}, ('page',)),
        _tool('revise_numeric_layout', 'Persist evidence-backed layout changes and make the new version current.',
              revise, {
                  'parent_version_id': _VERSION, 'evidence': _EVIDENCE,
                  'changes': _parameter(
                      'array', 'Changes are {table_id, cell:[row,column], value:[text,rowspan,colspan]|-1|null}, '
                      'or {table_id|context_id, updates:{...}}. New contexts need page, bbox and text. '
                      'Context relations link to tables with {table_id, position}.', items={'type': 'object'},
                  ),
              }, ('changes', 'evidence')),
        _tool('convert_numeric_tables', 'Extract source values using explicit region bindings and prepare a '
              'candidate for submission. Group regions in one segment only when their business scope agrees.',
              convert, {
                  'version_id': _VERSION,
                  'segments': _parameter(
                      'array', 'Each segment has id, measure:{quantity,denominator,basis,unit}, regions, '
                      'and optional conditions, evidence and not_applicable (exact text markers). '
                      'Each region has table_id, mode (cross or enumerated), rows and columns (zero-based '
                      'half-open, default whole grid). Enumerated mode selects one value column. Use '
                      'row_axes:{condition:{column,...}} and column_axes:{condition:{row,...}} where axis '
                      'bindings may specify integer:true or values:{source_label:condition_value}. '
                      'Optional column_conditions maps conditions to vectors for the selected columns, '
                      'header:{table_id,column_start?} inherits column headers, exclude_rows skips absolute '
                      'rows, and evidence references can be attached at both segment and region level.',
                      items={'type': 'object'},
                  ),
                  'unresolved': _parameter(
                      'array', 'Uncertain scopes with table_id, reason, evidence and optional rows, columns, '
                      'candidates and unknown_conditions. Matching observations retain their original text.',
                      items={'type': 'object'},
                  ),
              }, ('version_id', 'segments')),
        _tool('submit_numeric_table_result', 'Save a conversion from this turn with its exact layout version. '
              'A successful submission updates the local task result.', submit, {
                  'conversion_id': _parameter('string', 'ID from convert_numeric_tables.'),
                  'evidence': _EVIDENCE,
              }, ('conversion_id',)),
    ]


def _read_task(artifacts, record):
    submission = artifacts.read_result()
    if submission is not None:
        require_numeric_v2(submission['result'])
    current_version = artifacts.current_version_id
    version_id = submission['version_id'] if submission is not None else current_version
    return {**record, 'current_version_id': current_version, 'submission': submission,
            'versions': artifacts.version_chain(version_id)}


def read_numeric_table_task(*, pdf, layout, task_dir):
    """Reopen the latest execution record and saved submission using the original inputs.

    A failed turn can leave an earlier submission available. The execution
    record's submitted_this_run flag indicates whether the latest turn saved it.
    """
    task_dir = _local_path(task_dir)
    record = json.loads((task_dir / 'run.json').read_bytes())
    return _read_task(TaskArtifacts(pdf, layout, task_dir), record)


def run_numeric_table_task(*, task_id, goal, pdf, layout, task_dir, session_config):
    """Run one external Codex turn over the supplied PDF and layout and persist its receipt.

    PDF and layout accept the same bytes, dict and path inputs as TaskArtifacts.
    Use a dedicated directory for each task and serialize calls to that directory.
    A subsequent turn with the same task ID can use its saved revisions.
    """
    record = {'task_id': task_id, 'status': 'failed', 'submitted_this_run': False, 'external': None}
    try:
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError('task_id_required')
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError('task_goal_required')
        task_dir = _local_path(task_dir)
        run_path = task_dir / 'run.json'
        if run_path.exists() and json.loads(run_path.read_bytes())['task_id'] != task_id:
            raise ValueError('task_id_mismatch')
        artifacts = TaskArtifacts(pdf, layout, task_dir)
        current_version = artifacts.current_version_id
    except Exception as exc:
        return {**record, 'error': {'stage': 'prepare', **_error(exc)}, 'submission': None}

    system_message = (
        'You are working on one local numeric-table document. '
        f'Original PDF SHA-256: {artifacts.source_sha256}. '
        f'Current layout version: {current_version}. '
        'Use describe_numeric_layout for table references and page context. Select which regions and '
        'evidence to inspect for the goal. When evidence supports a correction, you can revise the layout '
        'and work from the returned version. Bind conditions and quantity per denominator and basis from '
        'the evidence. Record uncertain scopes and competing interpretations while delivering verified '
        'observations. Submit the conversion you want to deliver using submit_numeric_table_result.'
    )
    submitted = []
    host = run_external(goal, system_message, session_config, task_id, _task_tools(artifacts, submitted))
    record.update(status=host['status'], external=host, submitted_this_run=bool(submitted))
    try:
        result = _read_task(artifacts, record)
        if host['status'] == 'completed':
            if submitted:
                record['status'] = 'partial' if result['submission']['result']['status'] == 'partial' else 'completed'
            else:
                record.update(status='incomplete', error={'stage': 'submission', 'message': 'no_result_submitted'})
        _write_bytes(run_path, _json_bytes(record))
        return {**result, **record}
    except Exception as exc:
        return {**record, 'status': 'failed', 'error': {'stage': 'persist', **_error(exc)}, 'submission': None}
