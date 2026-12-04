"""Execute version-bound benefit formulas for normal or strict calculations."""

from collections import defaultdict
from decimal import Decimal, localcontext
from functools import lru_cache
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StringConstraints

from .benefit_expressions import Evaluation, NOT_APPLICABLE, Unavailable, _number, validate_expression
from .benefit_scenarios import ASSUMPTION_VERSION, DEFAULT_MODE, BenefitAssumption, BenefitMode, plan_assumptions
from .illustration import Conditions, RateConditions, illustration, money, read_external, supported
from .illustration_rules import digest
from .external_cash_value import is_cash_model


Key = Annotated[str, StringConstraints(min_length=1, max_length=128, strip_whitespace=True)]
Fact = StrictBool | StrictInt | Annotated[str, StringConstraints(max_length=256)] | None
Status = Literal['calculated', 'not_applicable', 'missing_input', 'unverified']


class YearEndValuation(RateConditions):
    table_key: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    policy_year: Annotated[int, Field(strict=True, ge=0, le=130)]
    verified_year_end_equivalence: StrictBool
    bonus_amount: Decimal | None = Field(default=None, ge=0, lt=Decimal('1e14'), max_digits=64)
    paid_up_addition_amount: Decimal | None = Field(default=None, ge=0, lt=Decimal('1e14'), max_digits=64)


class BenefitInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    group_keys: list[Key] = Field(min_length=1, max_length=30)
    mode: BenefitMode = DEFAULT_MODE
    facts: dict[Key, Fact] = Field(default_factory=dict, max_length=150)
    valuations: dict[Key, YearEndValuation] = Field(default_factory=dict, max_length=20)


class BenefitTrace(BaseModel):
    status: Status
    amount: str | None
    branch_id: str | None = None
    reason: str | None = None
    missing_inputs: list[str] = Field(default_factory=list)
    used_facts: dict[str, Fact] = Field(default_factory=dict)
    input_facts: dict[str, Fact] = Field(default_factory=dict)
    used_assumptions: dict[str, BenefitAssumption] = Field(default_factory=dict)
    expression: list | int | str | bool | None = None
    conditions: list = Field(default_factory=list)
    used_results: list[str] = Field(default_factory=list)
    valuations: dict = Field(default_factory=dict)
    state: dict | None = None


class BenefitComponent(BenefitTrace):
    result_key: str
    source: dict


class BenefitGroup(BaseModel):
    group_key: str
    components: list[BenefitComponent]
    settlement: BenefitTrace


class BenefitResult(BaseModel):
    product_id: int
    mode: BenefitMode
    assumption_version: str | None
    available_group_keys: list[str]
    groups: list[BenefitGroup]
    # Includes referenced formula results outside the selected responsibility groups.
    dependencies: dict[str, BenefitComponent]


def _positive(value):
    return type(value) is int and value > 0


def _key(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 128


def _branches(plan):
    branches = plan.get('branches')
    if not isinstance(branches, list) or not branches:
        raise ValueError('benefit_branches_required')
    names = set()
    dependencies = set()
    for idx, branch in enumerate(branches):
        if not isinstance(branch, dict) or not _key(branch.get('id')) or branch['id'] in names:
            raise ValueError('invalid_benefit_branch')
        names.add(branch['id'])
        if 'when' in branch:
            dependencies.update(validate_expression(branch['when']))
        elif idx != len(branches) - 1:
            raise ValueError('unconditional_benefit_branch_must_be_last')
        if 'amount' in branch:
            dependencies.update(validate_expression(branch['amount']))
        if 'state' in branch and not isinstance(branch['state'], dict):
            raise ValueError('invalid_benefit_state')
        if 'unverified' in branch and (not isinstance(branch['unverified'], str) or not branch['unverified'].strip()
                                       or {'amount', 'state', 'not_applicable'} & branch.keys()):
            raise ValueError('invalid_unverified_benefit_branch')
        if 'not_applicable' in branch and (branch['not_applicable'] is not True or {'amount', 'state'} & branch.keys()):
            raise ValueError('invalid_not_applicable_benefit_branch')
        if not {'amount', 'state', 'unverified', 'not_applicable'} & branch.keys():
            raise ValueError('benefit_branch_result_required')
        if branch.keys() - {'id', 'when', 'amount', 'unverified', 'state', 'not_applicable'}:
            raise ValueError('unknown_benefit_branch_field')
    return dependencies


def validate_registry(data):
    """Check the shipped registry structure and dependency graph."""
    if (not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1
            or not all(isinstance(data.get(key), list) for key in ('bindings', 'settlements'))):
        raise ValueError('invalid_benefit_registry_version')
    graph = {}
    groups = set()
    ids = set()
    for plan in data['bindings']:
        if (not isinstance(plan, dict) or not all(_positive(plan.get(k)) for k in ('product_id', 'formula_id', 'document_id'))
                or not all(_key(plan.get(k)) for k in ('result_key', 'group_key'))
                or not all(isinstance(plan.get(k), str) and re.fullmatch(r'[0-9a-f]{64}', plan[k])
                           for k in ('definition_sha256', 'evidence_sha256'))):
            raise ValueError('invalid_benefit_formula_binding')
        product = plan['product_id']
        node = (product, plan['result_key'])
        if node in graph or plan['formula_id'] in ids:
            raise ValueError('duplicate_benefit_formula_binding')
        ids.add(plan['formula_id'])
        groups.add((product, plan['group_key']))
        graph[node] = {(product, key) for key in _branches(plan)}
    settled = set()
    for plan in data['settlements']:
        if not isinstance(plan, dict) or not _positive(plan.get('product_id')) or not _key(plan.get('group_key')):
            raise ValueError('invalid_benefit_settlement')
        group = plan['product_id'], plan['group_key']
        if group not in groups or group in settled:
            raise ValueError('unknown_or_duplicate_benefit_group')
        settled.add(group)
        if any((group[0], key) not in graph for key in _branches(plan)):
            raise ValueError('unknown_benefit_settlement_dependency')
    if any(edges - graph.keys() for edges in graph.values()):
        raise ValueError('unknown_benefit_formula_dependency')
    try:
        tuple(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise ValueError('cyclic_benefit_formula_dependency') from exc
    return data


@lru_cache(maxsize=1)
def _registry():
    path = Path(__file__).with_name('benefit_bindings.json')
    if not path.is_file():
        return {'version': 1, 'bindings': [], 'settlements': []}
    return validate_registry(json.loads(path.read_bytes()))


def _trace(value, evaluator=None, branch=None, conditions=(), state=None):
    unavailable = isinstance(value, Unavailable)
    return dict(
        status=value.status if unavailable else 'calculated',
        amount=money(value) if not unavailable else None,
        reason=value.reason if unavailable else None,
        missing_inputs=list(value.missing) if unavailable else [],
        branch_id=branch['id'] if branch else None,
        expression=branch.get('amount') if branch else None,
        conditions=list(conditions),
        used_facts=dict(evaluator.used) if evaluator else {},
        input_facts=dict(evaluator.input_facts) if evaluator else {},
        used_assumptions=dict(evaluator.used_assumptions) if evaluator else {},
        used_results=list(evaluator.dependencies) if evaluator else [],
        valuations=dict(evaluator.valuations) if evaluator else {},
        state=state,
    )


def _execute(plan, facts, resolve, year_end_cash, assumptions):
    evaluator = Evaluation(facts, resolve, year_end_cash, assumptions=assumptions)
    conditions = []
    for branch in plan['branches']:
        condition = branch.get('when', True)
        conditions.append(condition)
        match = evaluator.evaluate(condition)
        if isinstance(match, Unavailable):
            return match, _trace(match, evaluator, branch, conditions)
        if type(match) is not bool:
            value = Unavailable('unverified', 'boolean_branch_condition_required')
            return value, _trace(value, evaluator, branch, conditions)
        if match:
            if 'unverified' in branch:
                value = Unavailable('unverified', branch['unverified'])
            elif branch.get('not_applicable'):
                value = NOT_APPLICABLE
            elif 'amount' in branch:
                value = evaluator.evaluate(branch['amount'])
                if not isinstance(value, Unavailable):
                    try:
                        value = _number(value)
                    except ValueError:
                        value = Unavailable('unverified', 'invalid_benefit_amount')
            else:
                value = None
            state = branch.get('state') if not isinstance(value, Unavailable) else None
            return value, _trace(value, evaluator, branch, conditions, state)
    return NOT_APPLICABLE, _trace(NOT_APPLICABLE, evaluator, conditions=conditions)


def _official_source(product_id, plan, rules):
    source = {k: plan[k] for k in ('formula_id', 'document_id', 'definition_sha256', 'evidence_sha256')}
    rule = rules.get(plan['formula_id'])
    if rule is None:
        return source, 'formula_not_current'
    definition = rule['definition']
    evidence = rule.get('evidence', [])
    if (rule['document_id'] != plan['document_id'] or definition.get('result_key') != plan['result_key']
            or definition.get('group_key') != plan['group_key'] or digest(definition) != plan['definition_sha256']
            or not evidence or digest(evidence) != plan['evidence_sha256']):
        return source, 'formula_or_evidence_version_mismatch'
    pages = rule.get('evidence_pages', [])
    if (definition.get('unresolved') or not supported(product_id, rule) or len(evidence) != len(pages)
            or any((page.get('document_id'), page.get('page_number'), page.get('layout_key'), page.get('reference'))
                   != (cite['document_id'], cite['page'], cite['layout_key'], cite['reference'])
                   for page, cite in zip(pages, evidence))):
        return source, 'formula_or_evidence_unverified'
    source.update(title=rule['title'], definition_version=definition['version'],
                  common_formula_bindings=definition.get('common_formula_bindings', []),
                  evidence=[{k: cite[k] for k in ('document_id', 'page', 'reference', 'quote',
                                                    'source_sha256', 'layout_sha256', 'layout_key')}
                            for cite in evidence])
    return source, None


def _no_cash_binding(target, version, evidence):
    return Unavailable('unverified', 'year_end_cash_binding_requires_formal_component'), {}


def _year_end_cash_edge(rule, target):
    edges = [edge for edge in rule['definition'].get('dependencies', ())
             if edge.get('engine') == 'external_cash_value.lookup' and edge.get('kind') == 'formula'
             and edge.get('timing') == 'year_end' and edge.get('target') == target]
    return edges[0] if len(edges) == 1 else None


def _year_end_cash_model(product_id, rules, edge, version, evidence):
    model = rules.get(edge.get('formula_id'))
    if model is None:
        return None, 'year_end_cash_model_unavailable'
    definition = model['definition']
    if (model['document_id'] != edge.get('formula_document_id')
            or definition.get('result_key') != edge.get('result_key')
            or definition.get('source_sha256') != edge.get('source_sha256')
            or digest(definition) != version or digest(model.get('evidence', [])) != evidence):
        return None, 'year_end_cash_model_version_mismatch'
    if (not is_cash_model(definition) or not model.get('evidence')
            or len(model.get('evidence_pages', [])) != len(model['evidence']) or not supported(product_id, model)):
        return None, 'year_end_cash_model_unavailable'
    return model, None


def _year_end_cash(product_id, rule, snapshot, rules, lookup, valuations, target, version, evidence):
    edge = _year_end_cash_edge(rule, target)
    if edge is None:
        return Unavailable('unverified', 'year_end_cash_edge_unverified'), {}
    valuation = valuations.get(target)
    if valuation is None:
        return Unavailable('missing_input', missing=(f'valuations.{target}',)), {}
    receipt = {'input': valuation.model_dump(mode='json')}
    if not valuation.verified_year_end_equivalence or valuation.table_key not in edge.get('table_keys', ()):
        return Unavailable('unverified', 'year_end_cash_timing_or_table_unverified'), receipt
    model, issue = _year_end_cash_model(product_id, rules, edge, version, evidence)
    if issue:
        return Unavailable('unverified', issue), receipt
    definition = model['definition']
    table = definition.get('tables', {}).get(valuation.table_key)
    if not table:
        return Unavailable('unverified', 'year_end_cash_model_unavailable'), receipt
    axes = valuation.rate_coordinates()
    sex = {'男': 'male', '女': 'female'}.get(table.get('sex'))
    expected_mode = 'single' if valuation.is_single else 'annual'
    if (valuation.age is None or valuation.sex != sex or axes.get('payment_years') != table.get('payment_years')
            or table.get('timing', 'year_end') != 'year_end'
            or table.get('payment_mode', 'annual') != expected_mode
            or any(axes.get(key) != value for key, value in table.get('rate_conditions', {}).items())):
        return Unavailable('unverified', 'year_end_cash_coordinates_unverified'), receipt
    conditions = Conditions.model_validate(valuation.model_dump(exclude={'verified_year_end_equivalence', 'policy_year'}))
    evidence_snapshot = {**snapshot, 'formulas': [model]} if isinstance(snapshot, dict) else [model]
    computed = illustration(product_id, evidence_snapshot, conditions, lookup, years=[valuation.policy_year])
    source = computed.get('source', {})
    basis = source.get('cash_value_basis', {})
    row = next(iter(computed['rows']), {})
    field = basis.get('input')
    amount = getattr(valuation, field, None) if field else None
    receipt.update(source=source, quality=row.get('quality'), original_cash_value_cell=row.get('original_cash_value_cell'),
                   definition_sha256=version, evidence_sha256=evidence)
    if field and amount is None:
        return Unavailable('missing_input', missing=(f'valuations.{target}.{field}',)), receipt
    if (row.get('source_year') != valuation.policy_year or row.get('cash_value') is None
            or amount is None or basis.get('amount') is None or Decimal(basis['amount']) != amount):
        return Unavailable('unverified', 'year_end_cash_value_unverified'), receipt
    return Decimal(row['cash_value']), receipt


def _product_bindings(product_id, snapshot, registry):
    data = _registry() if registry is None else registry
    groups = defaultdict(list)
    plans = {}
    for plan in data['bindings']:
        if plan['product_id'] == product_id:
            plans[plan['result_key']] = plan
            groups[plan['group_key']].append(plan['result_key'])
    settlement_plans = {plan['group_key']: plan for plan in data['settlements'] if plan['product_id'] == product_id}
    rules = {row['id']: row for row in (snapshot if isinstance(snapshot, list) else snapshot['formulas'])}
    return plans, groups, settlement_plans, rules


def calculate_benefits(product_id, snapshot, request, *, registry=None, lookup=read_external):
    plans, groups, settlement_plans, rules = _product_bindings(product_id, snapshot, registry)
    completed = {}
    rejected = set()
    normal = request.mode == 'normal'
    reviewed_assumptions = {}

    def resolve(key):
        value, detail = resolve_component(key)
        if value is None:
            value = Unavailable('unverified', f'amountless_dependency:{key}')
        return value, detail

    def resolve_component(key):
        if key not in completed:
            plan = plans[key]
            source, issue = _official_source(product_id, plan, rules)
            if issue:
                rejected.add(key)
                value = Unavailable('unverified', issue)
                detail = _trace(value)
            else:
                def year_end_cash(target, version, evidence):
                    return _year_end_cash(product_id, rules[plan['formula_id']], snapshot, rules, lookup,
                                          request.valuations, target, version, evidence)

                assumptions = plan_assumptions(plan) if normal else {}
                reviewed_assumptions[key] = assumptions
                value, detail = _execute(plan, request.facts, resolve, year_end_cash, assumptions)
            completed[key] = value, dict(detail, result_key=key, source=source)
        return completed[key]

    output = []
    listed = set()
    with localcontext(prec=144):
        for group in dict.fromkeys(request.group_keys):
            names = groups.get(group, [])
            listed.update(names)
            components = [resolve_component(key)[1] for key in names]
            if rejected.intersection(names):
                settlement = _trace(Unavailable('unverified', 'group_formula_version_unverified'))
            elif group in settlement_plans:
                # Settlement has no separate formula source. Its defaults must
                # also occur in the verified components of this group.
                assumptions = {fact: rule for key in names for fact, rule in reviewed_assumptions[key].items()}
                _, settlement = _execute(settlement_plans[group], request.facts, resolve, _no_cash_binding, assumptions)
            elif len(names) == 1:
                settlement = {key: components[0][key] for key in BenefitTrace.model_fields}
            else:
                reason = 'settlement_not_bound' if names else 'benefit_group_not_bound'
                settlement = _trace(Unavailable('unverified', reason))
            output.append(dict(group_key=group, components=components, settlement=settlement))
    return dict(product_id=product_id, mode=request.mode, assumption_version=ASSUMPTION_VERSION if normal else None,
                available_group_keys=sorted(groups), groups=output,
                dependencies={key: detail for key, (_, detail) in completed.items() if key not in listed})
