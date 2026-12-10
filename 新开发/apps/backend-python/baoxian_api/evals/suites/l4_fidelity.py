"""Deterministic checks over trusted tool receipts and advisory text flags."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, DecimalException
from enum import StrEnum
import re

from ...illustration_tools import _display_cash


class FieldState(StrEnum):
    VALUE = "value"
    MISSING = "missing"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class Scope:
    company_id: int
    product_id: int
    revision: str
    report_period: str | None
    conditions: Mapping
    unit: str
    source: str

    def mapping(self):
        return {
            "company_id": self.company_id, "product_id": self.product_id,
            "revision": self.revision, "report_period": self.report_period,
            "conditions": self.conditions, "unit": self.unit, "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class ExpectedFact:
    tool_call_id: str
    path: tuple[str | int, ...]
    scope: Scope
    state: FieldState
    value: str | int | Decimal | None = None
    cash_value: bool = False
    tool: str = field(kw_only=True)


@dataclass(frozen=True, slots=True)
class FactCheck:
    tool_call_id: str
    path: tuple[str | int, ...]
    status: str
    reason: str


@dataclass(frozen=True, slots=True)
class FidelityResult:
    checks: tuple[FactCheck, ...]
    verified: int
    total: int
    structured_status: str
    text_status: str
    text_flags: tuple[str, ...]

    @property
    def coverage(self):
        return self.verified / self.total if self.total else None


_ABSENT = object()
_GUARANTEE = re.compile(r"(?:保证|确保|承诺)\s*(?:每年|一定|固定|最低)?\s*(?:分红|红利|收益)")
_NEGATION = re.compile(r"(?:不|不能|无法|不可|不得|并非|没有|无|切勿|从不)\s*$")


def flag_text(answer: str) -> tuple[str, ...]:
    """Return review hints. Only a wholly blank answer fails the text gate."""
    if not answer.strip():
        return ("empty_answer",)
    for match in _GUARANTEE.finditer(answer):
        if not _NEGATION.search(answer[:match.start()]):
            return ("guarantee_language",)
    return ()


def _equal(left, right):
    if isinstance(left, Mapping) and isinstance(right, Mapping):
        return left.keys() == right.keys() and all(_equal(left[key], right[key]) for key in left)
    if isinstance(left, (tuple, list)) and isinstance(right, (tuple, list)):
        return len(left) == len(right) and all(_equal(a, b) for a, b in zip(left, right))
    return type(left) is type(right) and left == right


def _field(payload, path):
    for segment in path:
        if isinstance(segment, str) and isinstance(payload, Mapping):
            payload = payload.get(segment, _ABSENT)
        elif type(segment) is int and isinstance(payload, (list, tuple)) and 0 <= segment < len(payload):
            payload = payload[segment]
        else:
            return _ABSENT
    return payload


def _decimal(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError("Expected a decimal string or exact number")
    amount = Decimal(value)
    if not amount.is_finite():
        raise ValueError("Expected a finite decimal")
    return amount


def _bindings(ref, path):
    provenance = ref.get("facts", ())
    return [fact for fact in provenance if isinstance(fact, Mapping)
            and _equal(fact.get("path"), path)] if isinstance(provenance, (list, tuple)) else []


def _scope_matches(scope, expected):
    return isinstance(scope, Mapping) and all(
        key in scope and _equal(scope[key], value) for key, value in expected.items()
    )


def _check(expected, refs):
    expected_scope = expected.scope.mapping()
    call = refs.get(expected.tool_call_id)
    if call is None:
        semantic = [(tool, ref) for tool, ref in refs.values() if any(
            _scope_matches(binding.get("scope"), expected_scope) for binding in _bindings(ref, expected.path)
        )]
        matches = [entry for entry in semantic if entry[0] == expected.tool]
        if len(matches) > 1:
            return "pending_review", "ambiguous_tool_call"
        if not matches:
            if semantic:
                return "failed", "tool_mismatch"
            # A sole call to the expected tool and field can expose a scope error.
            matches = [(tool, ref) for tool, ref in refs.values()
                       if tool == expected.tool and _bindings(ref, expected.path)]
            if len(matches) != 1:
                return "pending_review", "missing_or_ambiguous_tool_call"
        call = matches[0]
    tool, ref = call
    if tool != expected.tool:
        return "failed", "tool_mismatch"
    bindings = _bindings(ref, expected.path)
    if len(bindings) != 1 or not isinstance(ref.get("payload"), (Mapping, list, tuple)):
        return "pending_review", "missing_or_ambiguous_field_binding"
    binding = bindings[0]
    scope = binding.get("scope")
    if not isinstance(scope, Mapping) or not expected_scope.keys() <= scope.keys():
        return "pending_review", "incomplete_scope"
    if not _scope_matches(scope, expected_scope):
        return "failed", "scope_mismatch"
    try:
        state = FieldState(binding.get("state"))
    except ValueError:
        return "pending_review", "unknown_field_state"
    if state != expected.state:
        return "failed", "field_state_mismatch"

    value = _field(ref["payload"], expected.path)
    if state == FieldState.MISSING:
        valid = value is _ABSENT
    elif state == FieldState.NOT_APPLICABLE:
        valid = value is _ABSENT or value is None
    else:
        try:
            target = _decimal(expected.value)
            if expected.cash_value:
                target = Decimal(_display_cash(target))
            valid = _decimal(value) == target
        except (DecimalException, ValueError):
            valid = False
    return ("passed", "matched") if valid else ("failed", "value_mismatch")


def assess_fidelity(
    turn_id: str, receipt: Mapping, expected: Sequence[ExpectedFact], answer: str,
) -> FidelityResult:
    """Read tool_effects[].result_ref from an API-owned receipt.

    A reference carries turn_id, tool_call_id, payload and facts. Each fact binds a
    payload path to its source scope and explicit field state. Model text never
    supplies these bindings.
    """
    refs = {}
    invalid = bool(receipt and receipt.get("turn_id") != turn_id)
    effects = receipt.get("tool_effects", ())
    if turn_id and receipt.get("turn_id") == turn_id and isinstance(effects, (list, tuple)):
        for effect in effects:
            ref = effect.get("result_ref") if isinstance(effect, Mapping) else None
            if not isinstance(effect, Mapping) or effect.get("turn_id", turn_id) != turn_id:
                invalid = True
                continue
            if ref is None:
                continue
            call_id = ref.get("tool_call_id") if isinstance(ref, Mapping) else None
            if (not isinstance(call_id, str) or not call_id or call_id in refs
                or ref.get("turn_id") != turn_id
                or effect.get("tool_call_id", call_id) != call_id):
                invalid = True
                continue
            refs[call_id] = (effect.get("tool"), ref)
    checks = tuple(FactCheck(fact.tool_call_id, fact.path, *(
        ("failed", "invalid_tool_receipt_identity") if invalid else _check(fact, refs)
    )) for fact in expected)
    verified = sum(check.status != "pending_review" for check in checks)
    if any(check.status == "failed" for check in checks):
        structured_status = "failed"
    elif verified < len(checks):
        structured_status = "pending_review"
    else:
        structured_status = "passed" if checks else "not_applicable"
    flags = flag_text(answer)
    return FidelityResult(checks, verified, len(checks), structured_status,
                          "failed" if "empty_answer" in flags else "pending_review", flags)
