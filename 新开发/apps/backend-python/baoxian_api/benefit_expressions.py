"""Finite operations for reviewed benefit bindings."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import reduce
from operator import add, eq, ge, gt, le, lt, mul, ne, sub, truediv
import re
from typing import Literal, get_args


FactKind = Literal['decimal', 'integer', 'boolean', 'string', 'date']
TYPES = frozenset(get_args(FactKind))
_NUMBER = re.compile(r'-?[0-9]{1,64}(?:\.[0-9]{1,64})?')
_DATE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')


@dataclass(frozen=True)
class Unavailable:
    status: str
    reason: str | None = None
    missing: tuple[str, ...] = ()


NOT_APPLICABLE = Unavailable('not_applicable')


def _number(value):
    if type(value) not in (int, Decimal):
        raise ValueError('numeric_operand_required')
    number = Decimal(value)
    if not number.is_finite() or abs(number.adjusted()) > 500:
        raise ValueError('numeric_operand_out_of_range')
    return number


def _int(value):
    if type(value) is not int:
        raise ValueError('integer_operand_required')
    return value


def _bool(value):
    if type(value) is not bool:
        raise ValueError('boolean_operand_required')
    return value


def _decimal(value):
    if type(value) is int or isinstance(value, str) and _NUMBER.fullmatch(value):
        return Decimal(value)
    raise ValueError('decimal_string_required')


def _date(value):
    if type(value) is str and _DATE.fullmatch(value):
        return date.fromisoformat(value)
    raise ValueError('iso_date_required')


def _string(value):
    if type(value) is not str:
        raise ValueError('string_operand_required')
    return value


CONVERT = {'decimal': _decimal, 'integer': _int, 'boolean': _bool, 'string': _string, 'date': _date}


def _months(value, months):
    year, month = divmod((value.year - 1) * 12 + value.month - 1 + _int(months), 12)
    return date(year + 1, month + 1, min(value.day, monthrange(year + 1, month + 1)[1]))


def _age(start, end):
    if end < start:
        raise ValueError('event_precedes_start')
    years = end.year - start.year
    return years - (end < _months(start, years * 12))


def _year(start, end):
    years = _age(start, end)
    return years + (end != _months(start, years * 12))


def _power(base, exponent):
    if abs(exponent) > 1000 or exponent != exponent.to_integral_value():
        raise ValueError('invalid_power_exponent')
    return base ** int(exponent)


def _compare(operation, left, right):
    if type(left) is type(right) or type(left) in (int, Decimal) and type(right) in (int, Decimal):
        return operation(left, right)
    raise ValueError('comparison_type_mismatch')


_NUMERIC = {
    'add': (2, None, lambda *values: sum(values)),
    'sub': (2, 2, sub),
    'mul': (2, None, lambda *values: reduce(mul, values)),
    'div': (2, 2, truediv),
    'pow': (2, 2, _power),
    'min': (1, None, lambda *values: min(values)),
    'max': (1, None, lambda *values: max(values)),
    'neg': (1, 1, lambda value: -value),
    'sum_applicable': (1, None, lambda *values: sum(values)),
}
_COMPARISONS = {'eq': eq, 'ne': ne, 'lt': lt, 'lte': le, 'gt': gt, 'gte': ge}
_DATES = {
    'date_add_years': lambda value, years: _months(value, _int(years) * 12),
    'date_add_months': _months,
    'date_diff_days': lambda left, right: (left - right).days,
    'date_diff_months': lambda event, anchor: (event.year - anchor.year) * 12 + event.month - anchor.month,
    'age_years': _age,
    'policy_year': _year,
}
_ARITIES = {op: (low, high) for op, (low, high, _) in _NUMERIC.items()}
_ARITIES.update({op: (2, 2) for op in _COMPARISONS | _DATES})
_ARITIES.update(decimal=(1, 1), fact=(2, 2), result=(1, 1))
_ARITIES['year_end_cash'] = (3, 3)
_ARITIES.update({'and': (2, None), 'or': (2, None), 'not': (1, 1), 'if': (3, 3)})


def validate_expression(expression):
    """Validate syntax and yield any formal result references."""
    if type(expression) in (bool, int, str):
        return
    if not isinstance(expression, list) or not expression or not isinstance(expression[0], str):
        raise ValueError('invalid_benefit_expression')
    op, *args = expression
    low, high = _ARITIES.get(op, (-1, -1))
    if not low <= len(args) or high is not None and len(args) > high:
        raise ValueError(f'invalid_benefit_operation:{op}')
    if op in ('fact', 'result'):
        if not isinstance(args[0], str) or not args[0].strip():
            raise ValueError(f'invalid_benefit_reference:{op}')
        if op == 'result':
            yield args[0]
        elif not isinstance(args[1], str) or args[1] not in TYPES:
            raise ValueError('invalid_benefit_fact_type')
    elif op == 'year_end_cash':
        if (not isinstance(args[0], str) or not args[0].strip()
                or any(not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{64}', value) for value in args[1:])):
            raise ValueError('invalid_benefit_cash_reference')
    elif op == 'decimal':
        _decimal(args[0])
    else:
        for arg in args:
            yield from validate_expression(arg)


def expression_references(expression, required):
    if not isinstance(expression, list):
        return
    op, *args = expression
    if op in ('fact', 'result', 'year_end_cash'):
        yield op, args, required
    elif op != 'decimal':
        for index, arg in enumerate(args):
            yield from expression_references(arg, required and (index == 0 or op not in ('and', 'or', 'if')))


def unresolved(values):
    failures = [value for value in values if isinstance(value, Unavailable)]
    if not failures:
        return None
    missing = tuple(sorted({name for failure in failures for name in failure.missing}))
    for status in ('unverified', 'missing_input', 'not_applicable'):
        if failure := next((item for item in failures if item.status == status), None):
            return Unavailable(status, failure.reason, missing)
    raise ValueError('invalid_unavailable_status')


class Evaluation:
    def __init__(self, facts, result, year_end_cash, *, assumptions=None):
        self.facts = facts
        self.assumptions = assumptions or {}
        self.input_facts = {}
        self.used_assumptions = {}
        self.result = result
        self.used = {}
        self.dependencies = {}
        self.year_end_cash = year_end_cash
        self.valuations = {}

    def evaluate(self, expression):
        try:
            return self._evaluate(expression)
        except (ValueError, TypeError, ArithmeticError, AttributeError) as exc:
            return Unavailable('unverified', f'calculation_invalid:{exc}')

    def _evaluate(self, expression):
        if not isinstance(expression, list):
            return expression
        op, *args = expression
        if op == 'decimal':
            return _decimal(args[0])
        if op == 'fact':
            name, kind = args
            value = self.facts.get(name)
            if name in self.facts:
                self.input_facts[name] = value
            elif assumption := self.assumptions.get((name, kind)):
                value = assumption.value
                self.used_assumptions[name] = assumption.model_dump()
            if value is None:
                return Unavailable('missing_input', missing=(name,))
            self.used[name] = value
            try:
                return CONVERT[kind](value)
            except ValueError:
                return Unavailable('unverified', f'invalid_fact:{name}:{kind}')
        if op == 'result':
            name = args[0]
            amount, detail = self.result(name)
            self.dependencies[name] = detail
            self.used.update(detail['used_facts'])
            self.input_facts.update(detail['input_facts'])
            self.used_assumptions.update(detail['used_assumptions'])
            return amount
        if op == 'year_end_cash':
            target, version, evidence = args
            value, receipt = self.year_end_cash(target, version, evidence)
            self.valuations[target] = receipt
            return value
        if op in ('and', 'or'):
            bound = op == 'or'
            values = []
            for arg in args:
                item = self.evaluate(arg)
                if not isinstance(item, Unavailable) and _bool(item) == bound:
                    return bound
                values.append(item)
            return unresolved(values) or not bound
        if op == 'if':
            condition = self.evaluate(args[0])
            if isinstance(condition, Unavailable):
                return condition
            return self.evaluate(args[1] if _bool(condition) else args[2])
        values = [self.evaluate(arg) for arg in args]
        if op == 'sum_applicable':
            values = [value for value in values if value != NOT_APPLICABLE]
            if not values:
                return NOT_APPLICABLE
        if failure := unresolved(values):
            return failure
        if op == 'not':
            return not _bool(values[0])
        if op in _COMPARISONS:
            return _compare(_COMPARISONS[op], *values)
        if op in _DATES:
            return _DATES[op](*values)
        return _NUMERIC[op][2](*map(_number, values))
