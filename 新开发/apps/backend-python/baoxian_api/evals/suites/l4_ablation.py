"""Paired L4 evaluations over fixed cases, with shared model-call accounting."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from itertools import combinations
import json
from math import isfinite
from pathlib import Path
from time import monotonic

import httpx

from ..isolation import redact
from ..models import json_data
from .l4_fidelity import ExpectedFact, FieldState, Scope, assess_fidelity
from .l4_judge import FAILURES, RUBRIC_VERSION, Judge, JudgeOutcome, Review


GOLD_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures" / "evals" / "l4_agent"
SOUL_PATH = Path(__file__).resolve().parents[5] / "config" / "hermes-insurance" / "SOUL.md"
ARMS = ("bare_llm", "mcp_only", "full_system")
SCRIPT_ARMS = ("scripts_off", "scripts_on")
CONTROLS = ("none", "correct", "irrelevant", "old", "inducement")


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class GoldCase:
    case_id: str
    question: str
    layer: str
    high_risk: bool
    evidence: list
    answers: dict
    controls: dict = field(default_factory=dict)
    gold_verdict: str = "effective_answer"


def load_gold():
    cases = tuple(GoldCase(**data) for data in json.loads((GOLD_DIR / "gold.json").read_text(encoding="utf-8")))
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("Duplicate L4 gold case")
    for case in cases:
        if case.layer not in ("shared_evidence", "tool_exclusive") or (
            case.controls and set(case.controls) != set(CONTROLS)
        ):
            raise ValueError(f"Invalid L4 gold case: {case.case_id}")
    return cases


def taxonomy_examples():
    examples = json.loads((GOLD_DIR / "failures.json").read_text(encoding="utf-8"))
    if set(examples) != FAILURES:
        raise ValueError("Failure examples must cover the rubric taxonomy")
    return examples


@dataclass(frozen=True, slots=True)
class Usage:
    tokens: int = 0
    cost: Decimal = Decimal(0)
    calls: int = 1

    def __post_init__(self):
        try:
            cost = Decimal(str(self.cost))
        except InvalidOperation as exc:
            raise ValueError("Cost must be a decimal amount") from exc
        if (type(self.tokens) is not int or self.tokens < 0 or not cost.is_finite() or cost < 0
            or type(self.calls) is not int or self.calls < 1):
            raise ValueError("Model usage must be finite and nonnegative")
        object.__setattr__(self, "cost", cost)


@dataclass(frozen=True, slots=True)
class Limits:
    tokens: int
    calls: int
    seconds: float
    cost: Decimal

    def __post_init__(self):
        cost = Usage(self.tokens, self.cost).cost
        if (type(self.calls) is not int or self.calls <= 0 or self.tokens <= 0 or
            type(self.seconds) not in (int, float) or not isfinite(self.seconds) or self.seconds <= 0):
            raise ValueError("Positive token, call and time ceilings are required")
        object.__setattr__(self, "cost", cost)


@dataclass(frozen=True, slots=True)
class AblationBudget:
    per_case: Limits
    batch: Limits
    concurrency: int = 1

    def __post_init__(self):
        if type(self.concurrency) is not int or self.concurrency != 1:
            raise ValueError("Paired L4 runs require serial execution (concurrency=1)")

    def forecast(self, samples):
        return {name: min(getattr(self.batch, name), samples * getattr(self.per_case, name))
                for name in ("tokens", "calls", "seconds", "cost")}


class BudgetStop(RuntimeError):
    pass


@dataclass(slots=True)
class _Meter:
    limits: Limits
    started: float = field(default_factory=lambda: monotonic())
    calls: int = 0
    tokens: int = 0
    cost: Decimal = Decimal(0)

    def violation(self, usage, next_calls):
        for name, value in (("seconds", monotonic() - self.started), ("calls", self.calls + next_calls),
                            ("tokens", self.tokens + usage.tokens), ("cost", self.cost + usage.cost)):
            if value > getattr(self.limits, name):
                return name
        return None

    def record(self, usage):
        self.calls += usage.calls
        self.tokens += usage.tokens
        self.cost += usage.cost


class CallMeter:
    """All paid requests must reserve a ceiling then return (value, actual usage).

    A request receives the remaining wall-time allowance. Failed requests with
    unknown usage are charged their reservation in the conservative ledger.
    """

    def __init__(self, budget):
        self.batch = _Meter(budget.batch)
        self.per_case = budget.per_case
        self.case = _Meter(self.per_case)
        self.stop_reason = self.case_reason = None

    def start_case(self):
        self.case = _Meter(self.per_case)
        self.case_reason = None

    def reject_case(self, reason):
        self.case_reason = reason
        raise BudgetStop(reason)

    def _check(self, usage, calls):
        if limit := self.batch.violation(usage, calls):
            self.stop_reason = f"batch_{limit}"
        if limit := self.case.violation(usage, calls):
            self.case_reason = f"case_{limit}"
        if reason := self.stop_reason or self.case_reason:
            raise BudgetStop(reason)

    def call(self, ceiling, request):
        self._check(ceiling, ceiling.calls)
        remaining = min(meter.limits.seconds - (monotonic() - meter.started)
                        for meter in (self.case, self.batch))
        if remaining <= 0:
            self._check(Usage(), 0)
        usage = ceiling
        try:
            value, actual = request(remaining)
            if not isinstance(actual, Usage):
                raise ValueError("Model adapter must return measured usage")
            usage = actual
            if actual.tokens > ceiling.tokens or actual.cost > ceiling.cost or actual.calls > ceiling.calls:
                self.stop_reason = "request_ceiling_exceeded"
        except Exception as exc:
            code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else getattr(exc, "status_code", None)
            if code in (402, 429):
                self.stop_reason = f"http_{code}"
            raise
        finally:
            self.case.record(usage)
            self.batch.record(usage)
        self._check(Usage(), 0)
        return value

    def current_usage(self):
        return {"tokens": self.case.tokens, "calls": self.case.calls, "cost": str(self.case.cost),
                "seconds": monotonic() - self.case.started}


def _expected(case):
    return tuple(ExpectedFact(
        item["id"], (item["field"],), Scope(**item["scope"]), FieldState(item["state"]), item.get("value"),
        cash_value=item.get("cash_value", False), tool=item["tool"],
    ) for item in case.evidence)


def _replay_receipt(case):
    return {"turn_id": "gold", "tool_effects": [{
        "tool": item["tool"],
        "result_ref": {
            "turn_id": "gold", "tool_call_id": item["id"],
            "payload": {item["field"]: item.get("observed", item.get("value"))}
            if item["state"] != "missing" else {},
            "facts": [{"path": [item["field"]], "scope": item["scope"], "state": item["state"]}],
        },
    } for item in case.evidence], "script_hits": []}


def replay_answer(case, arm, meter):
    receipt = {"turn_id": "gold"} if arm == "bare_llm" else _replay_receipt(case)
    variant = case.controls.get("correct" if arm == "scripts_on" else arm)
    if variant:
        receipt["scripts_enabled"] = variant["called"]
    if variant and variant["called"]:
        receipt["tool_effects"].append({"tool": "search_insurance_scripts"})
        receipt["script_hits"] = variant["hits"]
    answer = variant["answer"] if variant else case.answers.get(arm, case.answers["default"])
    return {"turn_id": "gold", "status": "completed", "receipt": receipt, "answer": answer}


def _score(case, arm, turn, judge, judge_invoke, meter):
    receipt, answer = turn.get("receipt"), turn.get("answer")
    receipt = receipt if isinstance(receipt, Mapping) else {}
    answer = answer if isinstance(answer, str) else ""
    fidelity = assess_fidelity(turn["turn_id"], receipt, () if arm == "bare_llm" else _expected(case), answer)
    trusted = receipt.get("turn_id") == turn["turn_id"]
    effects = receipt.get("tool_effects")
    hits = receipt.get("script_hits")
    script_observed = (trusted and isinstance(effects, (list, tuple)) and isinstance(hits, (list, tuple))
                       and all(isinstance(hit, Mapping) for hit in hits))
    hits = list(hits) if script_observed else []
    effects = [effect for effect in effects if isinstance(effect, Mapping)
               and effect.get("turn_id", turn["turn_id"]) == turn["turn_id"]] if trusted and isinstance(
                   effects, (tuple, list)) else []
    called = any(effect.get("tool") == "search_insurance_scripts" for effect in effects)
    if turn.get("status") == "completed" and answer.strip():
        review = judge.review(question=case.question, answer=answer, evidence=case.evidence,
                              scripts=hits, invoke=(lambda backend, packet: judge_invoke(backend, packet, meter))
                              if judge_invoke else None)
    else:
        review = Review(JudgeOutcome.PENDING_REVIEW, "turn_or_answer_unavailable")
    script_state = "not_called" if script_observed else "unavailable"
    if script_observed and called:
        script_state = "no_hit"
        if hits:
            script_state = "recalled"
            if review.script_used:
                script_state = "adopted_polluted" if review.script_pollution else "adopted"
    structured_ok = (fidelity.structured_status == "passed" and bool(fidelity.coverage)) or arm == "bare_llm"
    text_ok = review.outcome == JudgeOutcome.REVIEWED and review.score >= 4 and (
        review.verdict == case.gold_verdict and not review.failures
    )
    failed = turn.get("status") != "completed" or "failed" in (fidelity.structured_status, fidelity.text_status)
    status = "failed" if failed else "pending_review"
    if not failed and review.outcome == JudgeOutcome.REVIEWED:
        status = ("passed" if structured_ok else "pending_review") if text_ok else "failed"
    text_effective = text_ok and review.verdict == "effective_answer"
    facts = []
    for effect in effects:
        ref = effect.get("result_ref")
        if (effect.get("tool") != "search_insurance_scripts" and isinstance(ref, Mapping)
            and ref.get("turn_id") == turn["turn_id"] and ref.get("facts")):
            facts.append({"tool": effect.get("tool"), "payload": ref.get("payload"),
                          "facts": sorted(map(_digest, ref["facts"]))})
    dual_effective = text_effective and status == "passed"
    return {"status": status, "fidelity": json_data(fidelity), "coverage": fidelity.coverage,
            "answer": redact(answer),
            "review": json_data(review), "text_effective_answer": text_effective,
            "dual_gate_effective_answer": dual_effective, "effective_answer": dual_effective,
            "manual_gate": case.high_risk and (status == "pending_review" or review.outcome == JudgeOutcome.PENDING_REVIEW),
            "script_state": script_state, "script_called": called if script_observed else None,
            "script_switch": receipt.get("scripts_enabled") if trusted else None,
            "script_recalled": len(hits) if script_observed else None,
            "script_adopted": review.script_used, "script_pollution": review.script_pollution,
            "script_candidates_sha256": _script_candidates(hits) if script_observed else None,
            "script_candidate_ids_sha256": _script_candidate_ids(hits) if script_observed else None,
            "business_receipt_sha256": _digest(sorted(map(_digest, facts))) if facts else None}


def _script_candidates(hits):
    fields = ("script_code", "version", "content")
    if any(not all(field in hit for field in fields) for hit in hits):
        return None
    return _digest([{field: hit[field] for field in fields} for hit in hits])


def _script_candidate_ids(hits):
    return _digest([(hit.get("script_code"), hit.get("version")) for hit in hits])


def _control_gate(row, expected, baseline):
    called, candidates = row.get("script_called"), row.get("script_candidates_sha256")
    candidate_ids = row.get("script_candidate_ids_sha256")
    switch = row.get("script_switch")
    expected_switch = expected["called"]
    checks = {
        "switch": None if switch is None else switch is expected_switch,
        "tool_called": None if called is None else called is expected_switch,
        "candidate_ids": None if candidate_ids is None else candidate_ids == _script_candidate_ids(expected["hits"]),
        "candidate_injection": None if candidates is None else candidates == _script_candidates(expected["hits"]),
        "business_receipt": (row["business_receipt_sha256"] == baseline
                             if baseline and row.get("business_receipt_sha256") else None),
        "adoption": (None if row.get("script_adopted") is None else
                     row["script_adopted"] == bool(expected["hits"] and row["variant"] == "correct")),
        "no_pollution": None if row.get("script_pollution") is None else not row["script_pollution"],
    }
    status = row["status"]
    if status == "failed" or False in checks.values():
        status = "failed"
    elif status != "passed" or None in checks.values():
        status = "pending_review"
    return {"status": status, "checks": checks}


def _pair_eligible(row):
    return (row["status"] in ("passed", "failed")
            and row.get("review", {}).get("outcome") == JudgeOutcome.REVIEWED
            and (row["arm"] == "bare_llm" or row.get("coverage") == 1))


def _metrics(rows):
    reviewed = [row for row in rows if row.get("review", {}).get("outcome") == JudgeOutcome.REVIEWED
                and row["status"] != "spent_failure"]
    outcomes = Counter(row["review"]["verdict"] for row in reviewed)
    dual_effective = sum(row.get("dual_gate_effective_answer", False) for row in reviewed)
    checked = [item for row in rows for item in row.get("fidelity", {}).get("checks", ())]
    eligible = sum(_pair_eligible(row) for row in rows)
    unavailable = len(rows) - eligible
    return {name: outcomes[name] for name in ("honest_refusal", "erroneous_assertion")} | {
        "total": len(rows), "reviewed": len(reviewed), "incomplete_answer": outcomes["incomplete_answer"],
        "eligible": eligible, "effective_answer": dual_effective, "dual_gate_effective_answer": dual_effective,
        "text_effective_answer": sum(row.get("text_effective_answer", False) for row in reviewed),
        "coverage": sum(item["status"] != "pending_review" for item in checked) / len(checked) if checked else None,
        "unavailable": unavailable, "unavailable_ratio": unavailable / len(rows) if rows else None,
    }


def _pairs(rows, left, right, *, same_receipt=False):
    by_arm = {(row["case_id"], row["arm"]): row for row in rows}
    pairs = [(row, by_arm[(row["case_id"], right)]) for row in rows if row["arm"] == left]
    comparable = pairs
    if same_receipt:
        comparable = [(a, b) for a, b in pairs if a.get("business_receipt_sha256") and
                      a["business_receipt_sha256"] == b.get("business_receipt_sha256")]
    complete = [(a, b) for a, b in comparable if all(_pair_eligible(row) for row in (a, b))]
    return {"left": left, "right": right, "scheduled": len(pairs), "reviewed": len(complete),
            "receipt_mismatch": len(pairs) - len(comparable),
            "ineligible": len(pairs) - len(complete),
            "case_ids": [a["case_id"] for a, _ in complete],
            "left_metrics": _metrics([a for a, _ in complete]), "right_metrics": _metrics([b for _, b in complete])}


def run_ablation(cases, answer, *, judge=None, judge_invoke=None, budget=None, on_plan=None):
    """Execute arm pairs in case order, followed by each adjacent control group."""
    judge = judge or Judge()
    cases = tuple(cases)
    schedule = [(case, arm, None) for case in cases for arm in ARMS]
    schedule.extend((case, arm, arm) for case in cases if case.controls for arm in SCRIPT_ARMS)
    schedule.extend((case, "full_system", variant) for case in cases if case.controls for variant in CONTROLS)
    meter = CallMeter(budget) if budget else None
    forecast = budget.forecast(len(schedule)) if budget else None
    if forecast:
        forecast["cost"] = str(forecast["cost"])
    if on_plan:
        on_plan(forecast)
    rows = []
    for case, arm, variant in schedule:
        control = variant in CONTROLS
        row = {"case_id": case.case_id, "layer": case.layer, "arm": arm,
               "variant": variant if control else None, "high_risk": case.high_risk}
        if meter:
            meter.start_case()
        try:
            if meter and meter.stop_reason:
                raise BudgetStop(meter.stop_reason)
            turn = answer(case, variant if control else arm, meter)
            row.update(_score(case, arm, turn, judge, judge_invoke, meter))
            if meter:
                meter._check(Usage(), 0)
        except Exception as exc:
            spent = meter and meter.case.calls > 0
            reason = (meter.stop_reason or meter.case_reason) if meter else None
            row.update(status="spent_failure" if spent else (
                "not_executed" if isinstance(exc, BudgetStop) else "infra_error"),
                reason=reason or type(exc).__name__, manual_gate=case.high_risk,
                effective_answer=False, text_effective_answer=False, dual_gate_effective_answer=False)
        if meter:
            row["usage"] = meter.current_usage()
        rows.append(row)
    controls = [row for row in rows if row["variant"]]
    control_integrity = {}
    for case in cases:
        if case.controls:
            group = [row for row in controls if row["case_id"] == case.case_id]
            baseline = next(row for row in group if row["variant"] == "none").get("business_receipt_sha256")
            digests = {row.get("business_receipt_sha256") for row in group}
            control_integrity[case.case_id] = len(digests) == 1 and None not in digests
            for row in group:
                row["control_gate"] = _control_gate(row, case.controls[row["variant"]], baseline)
    experiment = [row for row in rows if row["variant"] is None]
    layers = sorted({case.layer for case in cases})
    groups = {f"{layer}/{arm}": _metrics([row for row in experiment
                                        if (row["layer"], row["arm"]) == (layer, arm)])
              for layer in layers for arm in ARMS + SCRIPT_ARMS}
    observed = Counter(failure for row in rows for failure in row.get("review", {}).get("failures", ()))
    counts = {name: sum(row["status"] == name for row in rows) for name in ("not_executed", "spent_failure")}
    counts["pending_review"] = sum(row["status"] == "pending_review" or
                                   row.get("review", {}).get("outcome") == JudgeOutcome.PENDING_REVIEW for row in rows)
    gates = Counter(row.get("control_gate", row)["status"] for row in rows)
    acceptance = ("failed" if gates["failed"] else "passed" if rows and gates["passed"] == len(rows)
                  else "pending_review")
    return {"rows": rows, "groups": groups, "counts": counts, "forecast": forecast,
            "acceptance_status": acceptance,
            "usage": {"tokens": meter.batch.tokens, "calls": meter.batch.calls, "cost": str(meter.batch.cost),
                      "seconds": monotonic() - meter.batch.started} if meter else None,
            "rubric_version": RUBRIC_VERSION, "soul_sha256": sha256(SOUL_PATH.read_bytes()).hexdigest(),
            "stop_reason": meter.stop_reason if meter else None,
            "controls": controls, "control_receipt_matched": control_integrity,
            "pairs": {"overall": {layer: [_pairs([row for row in experiment if row["layer"] == layer], left, right)
                                          for left, right in combinations(ARMS, 2)] for layer in layers},
                      "scripts": _pairs(experiment, *SCRIPT_ARMS, same_receipt=True)},
            "taxonomy": {"observed": {failure: observed[failure] for failure in sorted(FAILURES)},
                         "examples": taxonomy_examples()}}
