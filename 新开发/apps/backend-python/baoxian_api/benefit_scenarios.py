"""Versioned assumptions for normal illustrations of reviewed benefits."""

from typing import Literal

from pydantic import BaseModel, StrictBool, StrictInt

from .benefit_expressions import expression_references


BenefitMode = Literal['normal', 'strict']
DEFAULT_MODE: BenefitMode = 'normal'
ASSUMPTION_VERSION = 'normal-benefit-v1'


class BenefitAssumption(BaseModel):
    value: StrictBool | StrictInt
    description: str
    source: Literal['normal_benefit_rules'] = 'normal_benefit_rules'
    version: Literal['normal-benefit-v1'] = ASSUMPTION_VERSION


# Match the typed fact vocabulary of the reviewed bindings. Similar names
# can describe actual events or amounts and require independent input.
_RULES = {
    ('contract_in_force', 'boolean'): BenefitAssumption(value=True, description='假设合同在给付时点有效'),
    ('applicant_intent_caused_event', 'boolean'): BenefitAssumption(
        value=False, description='假设给付事件并非由投保人故意行为导致'),
    ('other_clause_exclusion_caused_event', 'boolean'): BenefitAssumption(
        value=False, description='假设给付事件未触发条款列明的其他免责'),
    ('suicide_caused_event', 'boolean'): BenefitAssumption(value=False, description='假设给付事件未由自杀导致'),
    ('deductible_debt', 'decimal'): BenefitAssumption(value=0, description='假设无欠交保费、保单贷款及其他可扣欠款'),
}


def plan_assumptions(plan):
    """Call with a plan whose formula and evidence already passed version checks."""
    return {
        tuple(args): _RULES[tuple(args)]
        for branch in plan['branches']
        for role in ('when', 'amount')
        for op, args, _ in expression_references(branch.get(role), False)
        if op == 'fact' and tuple(args) in _RULES
    }
