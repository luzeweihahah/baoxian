"""Version-pinned, typed template contracts. No repository or publication side effects.

Expansion here is a pure contract preview. The formal execution-plan adapter and
publication authorization live at the workflow boundary, not in this module.
"""

from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP, localcontext
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
from pathlib import Path
import re

from .benefit_expressions import Evaluation, Unavailable, _number, validate_expression
from .product_formulas import _digest, _id, _reading_scope, _snapshot, _text


class TemplateContractError(ValueError):
    def __init__(self, code, path='', detail=''):
        self.code, self.path, self.detail = code, path, detail
        super().__init__(f'{code}:{path}:{detail}')

    def as_dict(self):
        return dict(code=self.code, path=self.path, detail=self.detail)


def _require(condition, code, path='', detail=''):
    if not condition:
        raise TemplateContractError(code, path, detail)


def _fields(value, required, optional=(), path=''):
    _require(isinstance(value, dict), 'invalid_object', path)
    _require(not (set(value) - set(required) - set(optional)), 'illegal_override', path)
    _require(set(required) <= value.keys(), 'missing_field', path,
             ','.join(sorted(set(required) - value.keys())))


def content_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _spec(value, path):
    _fields(value, ('kind', 'unit'), ('timing', 'quantity'), path)
    units = dict(decimal=('CNY', '1'), integer=('count', 'years', 'days'),
                 boolean=('1',), date=('ISO-date',), string=('1',))
    _require(type(value.get('kind')) is str and type(value.get('unit')) is str
             and value['unit'] in units.get(value['kind'], ()), 'invalid_unit', path)
    _require('timing' not in value or value['timing'] in ('event_day', 'year_end'), 'invalid_timing', path)
    _require('quantity' not in value or _text(value['quantity']), 'invalid_quantity', path)
    return value['kind'], value['unit']


def _literal(value, spec, path):
    kind, _ = _spec({k: v for k, v in spec.items() if k not in ('min', 'max', 'choices')}, path)
    if kind == 'decimal':
        _require(type(value) is str and re.fullmatch(r'-?[0-9]{1,64}(?:\.[0-9]{1,64})?', value),
                 'invalid_parameter', path, 'decimal text required')
        parsed = Decimal(value)
    else:
        expected = dict(integer=int, boolean=bool, string=str)
        _require(type(value) is expected.get(kind), 'invalid_parameter', path)
        parsed = value
    _require('choices' not in spec or value in spec['choices'], 'invalid_parameter', path)
    for limit, operation in [('min', lambda a, b: a >= b), ('max', lambda a, b: a <= b)]:
        if limit in spec:
            bound = Decimal(spec[limit]) if kind == 'decimal' else spec[limit]
            _require(operation(parsed, bound), 'invalid_parameter', path, limit)
    return ['decimal', value] if kind == 'decimal' else value


BOOL = ('boolean', '1')


def _type(expression, inputs, params, depth=0):
    """Finite syntax and dimensional checks, before Evaluation sees any expression."""
    _require(depth <= 48, 'expression_limit')
    if type(expression) is bool:
        return BOOL
    if type(expression) is int:
        return ('integer', 'count')
    if type(expression) is str:
        return ('string', '1')
    _require(isinstance(expression, list) and expression and type(expression[0]) is str,
             'illegal_expression')
    op, *args = expression
    if op in ('input', 'param'):
        _require(len(args) == 1 and _text(args[0]), 'illegal_expression')
        table = inputs if op == 'input' else params
        _require(args[0] in table, 'unknown_reference', detail=str(args[0]))
        spec = table[args[0]]
        return spec['kind'], spec['unit']
    if op == 'decimal':
        _require(len(args) == 1, 'illegal_expression')
        _literal(args[0], {'kind': 'decimal', 'unit': '1'}, 'expression')
        return ('decimal', '1')
    arities = dict(add=(2, 64), sub=(2, 2), mul=(2, 2), div=(2, 2), min=(1, 64), max=(1, 64),
                   eq=(2, 2), ne=(2, 2), lt=(2, 2), lte=(2, 2), gt=(2, 2), gte=(2, 2),
                   **{'and': (2, 64), 'or': (2, 64), 'not': (1, 1), 'if': (3, 3)})
    _require(op in arities and arities[op][0] <= len(args) <= arities[op][1], 'illegal_expression', detail=op)
    types = [_type(arg, inputs, params, depth + 1) for arg in args]
    if op in ('and', 'or', 'not'):
        _require(all(item == BOOL for item in types), 'type_mismatch')
        return BOOL
    if op == 'if':
        _require(types[0] == BOOL and types[1] == types[2], 'type_mismatch')
        return types[1]
    if op in ('eq', 'ne', 'lt', 'lte', 'gt', 'gte'):
        _require(types[0] == types[1], 'unit_mismatch')
        return BOOL
    _require(all(item[0] in ('integer', 'decimal') for item in types), 'type_mismatch')
    if op in ('mul', 'div'):
        if op == 'div':
            _require(types[1][1] == '1', 'unit_mismatch')
            return ('decimal', types[0][1])
        _require('1' in (types[0][1], types[1][1]), 'unit_mismatch')
        return ('decimal', types[1][1] if types[0][1] == '1' else types[0][1])
    _require(all(item == types[0] for item in types), 'unit_mismatch')
    return types[0]


class TemplateCatalog:
    """A copied immutable-by-identity catalog; resolution always returns a copy."""
    def __init__(self, data):
        _fields(data, ('version', 'templates'))
        _require(type(data['version']) is int and data['version'] == 1, 'unknown_catalog_version')
        _require(isinstance(data['templates'], list), 'invalid_catalog')
        self._templates = {}
        for template in deepcopy(data['templates']):
            _fields(template, ('template_id', 'version', 'content_sha256', 'status', 'family', 'variant',
                               'applicability', 'inputs', 'params', 'output', 'rounding', 'branches', 'test_refs'))
            _require(_text(template['template_id']) and re.fullmatch(r'[a-z][a-z0-9_.]+', template['template_id'])
                     and _id(template['version']), 'invalid_template_identity')
            ref = f"{template['template_id']}@{template['version']}"
            _require(ref not in self._templates, 'duplicate_template_version', ref)
            _require(template['status'] in ('released', 'frozen'), 'invalid_template_status', ref)
            body = {k: v for k, v in template.items() if k not in ('content_sha256', 'status')}
            _require(_digest(template['content_sha256']) and content_digest(body) == template['content_sha256'],
                     'template_digest_mismatch', ref)
            _require(all(_text(template[k]) for k in ('family', 'variant', 'applicability'))
                     and isinstance(template['test_refs'], list) and template['test_refs']
                     and all(_text(v) for v in template['test_refs']), 'invalid_template_metadata', ref)
            _require(isinstance(template['inputs'], dict) and isinstance(template['params'], dict), 'invalid_slots', ref)
            for name, spec in template['inputs'].items():
                _require(_text(name), 'invalid_slot', ref)
                _spec(spec, name)
            for name, spec in template['params'].items():
                _fields(spec, ('kind', 'unit'), ('min', 'max', 'choices'), name)
                _spec({k: v for k, v in spec.items() if k not in ('min', 'max', 'choices')}, name)
            output_type = _spec(template['output'], ref)
            _require(output_type == ('decimal', 'CNY'), 'invalid_output', ref)
            _fields(template['rounding'], ('scale', 'mode'))
            _require(type(template['rounding']['scale']) is int and 0 <= template['rounding']['scale'] <= 8
                     and template['rounding']['mode'] == 'ROUND_HALF_UP', 'invalid_rounding', ref)
            _require(isinstance(template['branches'], list) and template['branches'], 'invalid_branches', ref)
            names = set()
            for branch in template['branches']:
                _fields(branch, ('id', 'when', 'amount'))
                _require(_text(branch['id']) and branch['id'] not in names, 'invalid_branch', ref)
                names.add(branch['id'])
                _require(_type(branch['when'], template['inputs'], template['params']) == BOOL, 'type_mismatch', ref)
                _require(_type(branch['amount'], template['inputs'], template['params']) == output_type,
                         'unit_mismatch', ref)
            self._templates[ref] = template

    @classmethod
    def builtin(cls):
        return cls(json.loads(Path(__file__).with_name('formula_templates.json').read_bytes()))

    def resolve(self, ref, content_sha256=None, *, historical=False):
        _require(type(ref) is str and ref in self._templates, 'unknown_template_version', str(ref))
        template = self._templates[ref]
        _require(historical or template['status'] != 'frozen', 'frozen_template_version', ref)
        _require(content_sha256 is None or content_sha256 == template['content_sha256'],
                 'template_digest_mismatch', ref)
        return deepcopy(template)

    def directory(self):
        return dict(version=1, templates=deepcopy(list(self._templates.values())))


def _expand(expr, binding, template, facts):
    if not isinstance(expr, list):
        return expr
    op, *args = expr
    if op == 'input':
        source = binding['bind'][args[0]]
        if 'fact' in source:
            return ['fact', source['fact'], facts[source['fact']]['kind']]
        if 'year_end_cash' in source:
            cash = source['year_end_cash']
            return ['year_end_cash', cash['target'], cash['definition_sha256'], cash['evidence_sha256']]
        return ['result', source['result']]
    if op == 'param':
        return _literal(binding['params'][args[0]], template['params'][args[0]], args[0])
    return [op, *[_expand(arg, binding, template, facts) for arg in args]]


def validate_adaptation(data, catalog=None):
    """Validate exact slots, scoped evidence, dimensions, declaration and closed DAG.

    Returns a defensive copy of the canonical source, not a second business source.
    No caller-supplied branch, expression, output or settlement override is accepted.
    """
    catalog = catalog or TemplateCatalog.builtin()
    _fields(data, ('version', 'product_id', 'edition', 'documents', 'facts', 'scope', 'bindings'))
    _require(type(data['version']) is int and data['version'] == 1, 'unknown_adaptation_version')
    _require(_id(data['product_id']) and _text(data['edition']), 'invalid_product_edition')
    _require(isinstance(data['documents'], list) and data['documents'], 'invalid_evidence_scope')
    documents = {}
    for doc in data['documents']:
        _fields(doc, ('document_id', 'source_sha256', 'layout_version', 'layout_sha256', 'pages'))
        _require(_id(doc['document_id']), 'invalid_document_id')
        _require(doc['document_id'] not in documents, 'duplicate_document')
        documents[doc['document_id']] = {**doc, 'complete': False}
    try:
        documents = _reading_scope(documents)
    except ValueError as exc:
        raise TemplateContractError('invalid_evidence_scope', detail=str(exc)) from exc
    _require(isinstance(data['facts'], dict), 'invalid_facts')
    for name, spec in data['facts'].items():
        _require(_text(name), 'invalid_fact_name')
        _spec(spec, name)
    scope = data['scope']
    _fields(scope, ('complete', 'included', 'pending'))
    _require(type(scope['complete']) is bool and all(isinstance(scope[k], list) for k in ('included', 'pending'))
             and all(_text(v) for k in ('included', 'pending') for v in scope[k]), 'invalid_declaration')
    _require(not scope['complete'] or not scope['pending'], 'incomplete_declaration')
    _require(isinstance(data['bindings'], list) and data['bindings'], 'invalid_bindings')
    bindings, templates = {}, {}
    for binding in data['bindings']:
        _fields(binding, ('result_key', 'group_key', 'use', 'content_sha256', 'params', 'bind',
                          'evidence', 'parameter_evidence'))
        key = binding['result_key']
        _require(_text(key) and _text(binding['group_key']), 'invalid_result_key')
        _require(key not in bindings, 'duplicate_result_key', str(key))
        _require(_digest(binding['content_sha256']), 'template_digest_required', key)
        templates[key] = catalog.resolve(binding['use'], binding['content_sha256'])
        bindings[key] = binding
    _require(len(scope['included']) == len(set(scope['included']))
             and set(scope['included']) == bindings.keys(), 'declaration_mismatch')
    result_specs = {key: template['output'] for key, template in templates.items()}
    graph = {}
    for key, binding in bindings.items():
        template = templates[key]
        for field, slots in [('params', template['params']), ('bind', template['inputs'])]:
            _require(isinstance(binding[field], dict), 'invalid_slots', key)
            _require(not (binding[field].keys() - slots.keys()), 'illegal_override', f'{key}.{field}')
            _require(not (slots.keys() - binding[field].keys()), 'missing_parameter' if field == 'params'
                     else 'missing_input_binding', f'{key}.{field}')
        for name, spec in template['params'].items():
            _literal(binding['params'][name], spec, f'{key}.{name}')
        graph[key] = set()
        for name, source in binding['bind'].items():
            _require(isinstance(source, dict) and len(source) == 1
                     and set(source) <= {'fact', 'result', 'year_end_cash'},
                     'illegal_input_binding', f'{key}.{name}')
            source_kind, target = next(iter(source.items()))
            if source_kind == 'year_end_cash':
                _require(template['inputs'][name].get('timing') == 'year_end', 'timing_mismatch', f'{key}.{name}')
                _require(_spec(template['inputs'][name], name) == ('decimal', 'CNY'), 'unit_mismatch', name)
                _fields(target, ('target', 'definition_sha256', 'evidence_sha256'))
                _require(_text(target['target']) and _digest(target['definition_sha256'])
                         and _digest(target['evidence_sha256']), 'invalid_cash_reference', f'{key}.{name}')
                continue
            _require(_text(target), 'invalid_reference', key)
            table = data['facts'] if source_kind == 'fact' else result_specs
            _require(target in table, 'unknown_reference', f'{key}.{name}')
            wanted, actual = template['inputs'][name], table[target]
            _require(_spec(wanted, name) == _spec(actual, target), 'unit_mismatch', f'{key}.{name}')
            _require(wanted.get('timing') == actual.get('timing'), 'timing_mismatch', f'{key}.{name}')
            if source_kind == 'result':
                graph[key].add(target)
        evidence = binding['evidence']
        _require(isinstance(evidence, list) and evidence, 'evidence_required', key)
        for cite in evidence:
            _require(isinstance(cite, dict), 'invalid_evidence', key)
            _require(_id(cite.get('document_id')), 'invalid_evidence', key)
            doc = documents.get(cite.get('document_id'))
            _require(doc is not None and _snapshot(cite) == _snapshot(doc), 'evidence_snapshot_mismatch', key)
            _require(_id(cite.get('page')) and (doc['pages'] is None or cite['page'] in doc['pages'])
                     and (_text(cite.get('reference')) or isinstance(cite.get('reference'), dict) and cite['reference'])
                     and _text(cite.get('quote')) and _text(cite.get('role')), 'invalid_evidence', key)
        _require(any(cite['role'] == 'primary' for cite in evidence), 'primary_evidence_required', key)
        refs = binding['parameter_evidence']
        _require(isinstance(refs, dict) and refs.keys() == template['params'].keys(), 'parameter_evidence_required', key)
        for name, indices in refs.items():
            _require(isinstance(indices, list) and indices and all(type(i) is int and 0 <= i < len(evidence)
                                                                 for i in indices), 'invalid_parameter_evidence', name)
        for branch in template['branches']:
            for field in ('when', 'amount'):
                expr = _expand(branch[field], binding, template, data['facts'])
                # Dimensions were checked on the symbolic template and exact slot
                # bindings above. Native Decimal literals deliberately carry no unit.
                try:
                    tuple(validate_expression(expr))
                except ValueError as exc:
                    raise TemplateContractError('illegal_expression', key, str(exc)) from exc
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise TemplateContractError('cyclic_dependency') from exc
    return deepcopy(data)


def evaluate_adaptation(data, facts, catalog=None, *, year_end_cash=None):
    """Pure, controlled contract preview; not a published benefit authorization."""
    catalog = catalog or TemplateCatalog.builtin()
    data = validate_adaptation(data, catalog)
    _require(isinstance(facts, dict) and not facts.keys() - data['facts'].keys(), 'unknown_input_fact')
    completed = {}
    bindings = {item['result_key']: item for item in data['bindings']}

    def resolve(key):
        if key in completed:
            return completed[key]
        binding = bindings[key]
        template = catalog.resolve(binding['use'], binding['content_sha256'])
        evaluator = Evaluation(facts, resolve, year_end_cash or (
            lambda *args: (Unavailable('unverified', 'year_end_resolver_required'), {})))
        value, branch_id = Unavailable('not_applicable'), None
        for branch in template['branches']:
            condition = evaluator.evaluate(_expand(branch['when'], binding, template, data['facts']))
            if isinstance(condition, Unavailable):
                value = condition
                break
            if condition:
                branch_id = branch['id']
                value = evaluator.evaluate(_expand(branch['amount'], binding, template, data['facts']))
                break
        quantum = Decimal(1).scaleb(-template['rounding']['scale'])
        rounded = None
        if not isinstance(value, Unavailable):
            try:
                value = _number(value)
                rounded = format(value.quantize(quantum, rounding=ROUND_HALF_UP), 'f')
            except (ValueError, ArithmeticError) as exc:
                value = Unavailable('unverified', f'invalid_template_amount:{exc}')
        failure = isinstance(value, Unavailable)
        detail = dict(status=value.status if failure else 'calculated',
                      amount=None if failure else rounded,
                      raw_amount=None if failure else format(value, 'f'),
                      branch_id=branch_id, reason=value.reason if failure else None,
                      missing_inputs=list(value.missing) if failure else [],
                      used_facts=evaluator.used, input_facts=evaluator.input_facts, used_assumptions={},
                      valuations=evaluator.valuations,
                      evidence=deepcopy(binding['evidence']), use=binding['use'],
                      content_sha256=binding['content_sha256'])
        completed[key] = value, detail
        return completed[key]

    with localcontext(prec=144):
        for key in bindings:
            resolve(key)
    return {key: detail for key, (_, detail) in completed.items()}
