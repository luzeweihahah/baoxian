from collections import defaultdict
from statistics import mean

from .models import CaseStatus, ComparisonReport
from .report import read_cases, read_meta, summarize


_JUDGED_STATUSES = {CaseStatus.PASSED, CaseStatus.FAILED}
_SCORED_STATUSES = _JUDGED_STATUSES | {CaseStatus.PENDING_REVIEW}


def _indexed(rows):
    return {(row["suite_id"], row["case_id"]): row for row in rows}


def _diff(base, candidate):
    return {"baseline": base, "candidate": candidate, "delta": candidate - base}


def compare_runs(baseline_dir, candidate_dir):
    base_meta, next_meta = read_meta(baseline_dir), read_meta(candidate_dir)
    reasons = []
    for field in ("resource_mode", "model_mode", "input_fingerprint"):
        if base_meta[field] != next_meta[field]:
            reasons.append(f"{field} differs")
    if set(base_meta["suite_ids"]) != set(next_meta["suite_ids"]):
        reasons.append("suite set differs")
    if reasons:
        return ComparisonReport(False, "incomparable", reasons=reasons)

    base_rows = read_cases(baseline_dir)
    try:
        next_rows = read_cases(candidate_dir)
    except FileNotFoundError:
        next_rows = []
    for row in base_rows + next_rows:
        if row["status"] == "budget_exhausted":
            row["status"] = CaseStatus.BUDGET_EXCEEDED
    base, candidate = _indexed(base_rows), _indexed(next_rows)
    coverage_regressions = {
        "/".join(key) for key, row in base.items()
        if row["deterministic_status"] and row["status"] == CaseStatus.PASSED
        and (key not in candidate or candidate[key]["status"] not in _JUDGED_STATUSES)
    }

    if base.keys() != candidate.keys():
        reasons.append("case set differs")
    for label, meta, rows, indexed in (
        ("baseline", base_meta, base_rows, base), ("candidate", next_meta, next_rows, candidate),
    ):
        planned = {tuple(key) for key in meta["case_ids"]}
        if len(rows) != len(indexed) or planned != indexed.keys():
            reasons.append(f"{label} case journal does not match its manifest")
    if reasons:
        return ComparisonReport(
            False, "regression" if coverage_regressions else "incomparable",
            reasons=reasons, regressions=sorted(coverage_regressions),
        )

    comparisons = defaultdict(list)
    regressions, fixes, excluded = set(coverage_regressions), set(), []
    for key in sorted(base):
        left, right = base[key], candidate[key]
        label = "/".join(key)
        statuses = {left["status"], right["status"]}
        if left["deterministic_status"] != right["deterministic_status"]:
            reasons.append(f"{label} uses different status scoring")
            continue

        pairs = []
        if statuses <= _JUDGED_STATUSES and left["deterministic_status"]:
            pairs.append(("pass_rate", left["status"] == CaseStatus.PASSED,
                          right["status"] == CaseStatus.PASSED))
        else:
            excluded.append(label)
        if statuses <= _SCORED_STATUSES:
            old_scores, new_scores = left["deterministic_metrics"], right["deterministic_metrics"]
            if old_scores.keys() != new_scores.keys():
                reasons.append(f"{label} has different deterministic metric keys")
                continue
            for metric in sorted(old_scores):
                pairs.append((metric, old_scores[metric], new_scores[metric]))

        for metric, old, new in pairs:
            comparisons[metric].append((old, new))
            if new < old:
                regressions.add(label)
            elif new > old:
                fixes.add(label)

    if reasons:
        return ComparisonReport(
            False, "regression" if coverage_regressions else "incomparable",
            reasons=reasons, regressions=sorted(coverage_regressions),
        )

    metrics = {}
    for metric, pairs in sorted(comparisons.items()):
        old, new = zip(*pairs)
        metrics[metric] = {**_diff(mean(old), mean(new)), "paired_cases": len(pairs)}
    base_summary, next_summary = summarize(base_rows), summarize(next_rows)
    usage = {
        name: _diff(getattr(base_summary, name), getattr(next_summary, name))
        for name in ("duration_seconds", "tokens", "cost")
    }
    status_counts = {
        status: _diff(base_summary.statuses[status], next_summary.statuses[status])
        for status in CaseStatus
    }
    return ComparisonReport(
        True, "regression" if regressions else "ok",
        regressions=sorted(regressions), fixes=sorted(fixes), excluded_from_pass_rate=excluded,
        metrics=metrics, usage=usage, status_counts=status_counts,
    )
