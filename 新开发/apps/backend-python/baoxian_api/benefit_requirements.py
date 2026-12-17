"""Describe inputs to reviewed benefit bindings without evaluating an event."""

from collections import deque
from functools import cache
from typing import Literal

from pydantic import BaseModel, Field

from .benefit_expressions import FactKind, expression_references
from .benefit_scenarios import ASSUMPTION_VERSION, DEFAULT_MODE, BenefitAssumption, BenefitMode, plan_assumptions
from .benefits import YearEndValuation, _official_source, _product_bindings, _year_end_cash_edge, _year_end_cash_model
from .illustration import cash_value_basis


Verification = Literal['verified', 'unverified']


class FactRequirement(BaseModel):
    key: str
    type: FactKind
    required: bool


class ValuationTable(BaseModel):
    table_key: str
    page: int
    table_id: str
    unit: str
    coordinates: dict
    basis_input: str | None
    basis_amount: str | None
    requires_rate: bool
    evidence: dict | None


class ValuationRequirement(BaseModel):
    target: str
    required: bool
    status: Verification
    reason: str | None = None
    source: dict
    tables: list[ValuationTable] = Field(default_factory=list)


class BranchRequirements(BaseModel):
    branch_id: str
    condition: list | int | str | bool
    outcome: Literal['amount', 'state', 'not_applicable', 'unverified']
    reason: str | None = None
    condition_facts: list[FactRequirement]
    amount_facts: list[FactRequirement]
    condition_results: list[str]
    amount_results: list[str]
    condition_valuations: list[ValuationRequirement]
    amount_valuations: list[ValuationRequirement]
    normal_assumptions: dict[str, BenefitAssumption]


class ComponentRequirements(BaseModel):
    group_key: str
    result_key: str
    status: Verification
    reason: str | None = None
    source: dict
    branches: list[BranchRequirements]


class SettlementRequirements(BaseModel):
    kind: Literal['explicit', 'component', 'unavailable']
    result_key: str | None = None
    reason: str | None = None
    branches: list[BranchRequirements] = Field(default_factory=list)


class GroupRequirements(BaseModel):
    group_key: str
    status: Literal['verified', 'unverified', 'not_bound']
    reason: str | None = None
    components: list[ComponentRequirements]
    settlement: SettlementRequirements


class BenefitRequirements(BaseModel):
    product_id: int
    default_mode: BenefitMode = DEFAULT_MODE
    assumption_version: str = ASSUMPTION_VERSION
    status: Literal['verified', 'partial', 'unverified', 'not_bound']
    available_group_keys: list[str]
    groups: list[GroupRequirements]
    dependencies: dict[str, ComponentRequirements]
    valuation_input_schema: dict


def _valuation_table(definition, key, table):
    field, basis_amount = cash_value_basis(definition, table)
    return ValuationTable(
        table_key=key, page=table['page'], table_id=table['table_id'], unit=table['unit'],
        coordinates={**table.get('rate_conditions', {}), 'sex': {'男': 'male', '女': 'female'}.get(table.get('sex')),
                     'payment_years': table.get('payment_years'), 'payment_mode': table.get('payment_mode', 'annual')},
        basis_input=field, basis_amount=str(basis_amount) if field else None,
        requires_rate=bool(table.get('requires_rate')), evidence=table.get('source'),
    )


def _valuation(product_id, rule, rules, args, required):
    target, version, evidence = args
    source = dict(definition_sha256=version, evidence_sha256=evidence)
    if rule is None:
        reason = 'year_end_cash_binding_requires_formal_component'
    elif (edge := _year_end_cash_edge(rule, target)) is None:
        reason = 'year_end_cash_edge_unverified'
    else:
        source.update(formula_id=edge.get('formula_id'), document_id=edge.get('formula_document_id'),
                      source_sha256=edge.get('source_sha256'))
        model, reason = _year_end_cash_model(product_id, rules, edge, version, evidence)
        if model is not None:
            definition = model['definition']
            tables = [_valuation_table(definition, key, table) for key in edge.get('table_keys', ())
                      if (table := definition['tables'].get(key)) and table.get('timing', 'year_end') == 'year_end']
            if tables:
                source.update(title=model['title'], evidence=model['evidence'])
                return ValuationRequirement(target=target, required=required, status='verified',
                                            source=source, tables=tables)
            reason = 'year_end_cash_model_unavailable'
    return ValuationRequirement(target=target, required=required, status='unverified', reason=reason, source=source)


def _expression_requirements(expression, required, valuation):
    facts = {}
    results = {}
    valuations = {}
    for op, args, needed in expression_references(expression, required):
        key = tuple(args)
        if op == 'fact':
            facts[key] = facts.get(key, False) or needed
        elif op == 'result':
            results[args[0]] = None
        else:
            valuations[key] = valuations.get(key, False) or needed
    return ([FactRequirement(key=key, type=kind, required=needed) for (key, kind), needed in facts.items()],
            list(results), [valuation(args, needed) for args, needed in valuations.items()])


def _describe_branches(plan, valuation, assumptions):
    branches = []
    for index, branch in enumerate(plan['branches']):
        condition = branch.get('when', True)
        condition_facts, condition_results, condition_valuations = _expression_requirements(
            condition, index == 0, valuation)
        amount_facts, amount_results, amount_valuations = _expression_requirements(
            branch.get('amount'), index == 0 and condition is True, valuation)
        outcome = next(key for key in ('amount', 'state', 'not_applicable', 'unverified') if key in branch)
        branches.append(BranchRequirements(
            branch_id=branch['id'], condition=condition, outcome=outcome, reason=branch.get('unverified'),
            condition_facts=condition_facts, amount_facts=amount_facts,
            condition_results=condition_results, amount_results=amount_results,
            condition_valuations=condition_valuations, amount_valuations=amount_valuations,
            normal_assumptions={fact.key: assumptions[fact.key, fact.type] for fact in (*condition_facts, *amount_facts)
                                if (fact.key, fact.type) in assumptions},
        ))
    return branches


def _describe_settlement(plan, components, valuation, assumptions):
    if not components:
        return SettlementRequirements(kind='unavailable', reason='benefit_group_not_bound')
    if any(component.status == 'unverified' for component in components):
        return SettlementRequirements(kind='unavailable', reason='group_formula_version_unverified')
    if plan is not None:
        return SettlementRequirements(kind='explicit', branches=_describe_branches(plan, valuation, assumptions))
    if len(components) == 1:
        return SettlementRequirements(kind='component', result_key=components[0].result_key)
    return SettlementRequirements(kind='unavailable', reason='settlement_not_bound')


def discover_benefit_requirements(product_id, snapshot, group_keys=None, *, registry=None):
    plans, groups, settlements, rules = _product_bindings(product_id, snapshot, registry)
    sources = {key: _official_source(product_id, plan, rules) for key, plan in plans.items()}

    @cache
    def assumptions_for(key):
        return {} if sources[key][1] else plan_assumptions(plans[key])

    @cache
    def describe_component(key):
        plan = plans[key]
        source, issue = sources[key]
        branches = [] if issue else _describe_branches(plan, lambda args, needed: _valuation(
            product_id, rules[plan['formula_id']], rules, args, needed), assumptions_for(key))
        return ComponentRequirements(group_key=plan['group_key'], result_key=key, source=source,
                                     status='unverified' if issue else 'verified', reason=issue, branches=branches)

    def describe_group(key):
        components = [describe_component(result) for result in groups.get(key, ())]
        settlement = _describe_settlement(
            settlements.get(key), components, lambda args, needed: _valuation(product_id, None, rules, args, needed),
            {fact: rule for component in components for fact, rule in assumptions_for(component.result_key).items()})
        if not components:
            status, reason = 'not_bound', 'benefit_group_not_bound'
        elif any(component.status == 'unverified' for component in components):
            status, reason = 'unverified', 'group_formula_version_unverified'
        else:
            status, reason = 'verified', None
        return GroupRequirements(group_key=key, status=status, reason=reason,
                                 components=components, settlement=settlement)

    selected = [describe_group(key) for key in dict.fromkeys(groups if group_keys is None else group_keys)]
    selected_components = [component for group in selected for component in group.components]
    pending = deque(branch for group in selected for branch in group.settlement.branches)
    pending.extend(branch for component in selected_components for branch in component.branches)
    seen = {component.result_key for component in selected_components}
    dependencies = {}
    while pending:
        branch = pending.popleft()
        for key in (*branch.condition_results, *branch.amount_results):
            if key not in seen:
                seen.add(key)
                dependencies[key] = component = describe_component(key)
                pending.extend(component.branches)
    available = sorted(group for group, keys in groups.items() if all(sources[key][1] is None for key in keys))
    if not groups:
        status = 'not_bound'
    elif not available:
        status = 'unverified'
    else:
        status = 'verified' if len(available) == len(groups) else 'partial'
    return BenefitRequirements(product_id=product_id, status=status, available_group_keys=available,
                               groups=selected, dependencies=dependencies,
                               valuation_input_schema=YearEndValuation.model_json_schema())
