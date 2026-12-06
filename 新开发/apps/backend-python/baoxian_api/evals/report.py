from html import escape
import json
from pathlib import Path

from .isolation import redact
from .models import CaseStatus, EvalRunSummary


def read_meta(run_dir):
    return json.loads((Path(run_dir) / "meta.json").read_text(encoding="utf-8"))


def read_cases(run_dir, *, allow_partial=False):
    rows = []
    with (Path(run_dir) / "cases.jsonl").open("rb") as stream:
        for line in stream:
            if allow_partial and not line.endswith(b"\n"):
                break
            rows.append(json.loads(line))
    return rows


def summarize(rows):
    def buckets():
        return dict.fromkeys(CaseStatus, 0)

    statuses, by_suite, by_tag = buckets(), {}, {}
    for row in rows:
        status = row["status"]
        statuses[status] += 1
        by_suite.setdefault(row["suite_id"], buckets())[status] += 1
        for tag in row["tags"]:
            by_tag.setdefault(tag, buckets())[status] += 1
    return EvalRunSummary(
        len(rows), statuses, by_suite, by_tag,
        sum(row["tokens"] for row in rows),
        sum(row["cost"] for row in rows),
        sum(row["duration_seconds"] for row in rows),
    )


def render_markdown_report(meta, rows):
    summary = summarize(rows)
    lines = [
        f"# Evaluation {meta['run_id']}", "",
        f"Resource mode `{meta['resource_mode']}` · model mode `{meta['model_mode']}`", "",
        f"Cases {summary.total_cases} · tokens {summary.tokens} · "
        f"cost {summary.cost:.6g} · case time {summary.duration_seconds:.3f} s", "",
        "## Statuses", "",
    ]
    lines.extend(f"- {status} · {count}" for status, count in summary.statuses.items())
    for title, groups in (("By suite", summary.by_suite), ("By tag", summary.by_tag)):
        lines.extend(("", f"## {title}", ""))
        if not groups:
            lines.append("- None")
        for name, counts in sorted(groups.items()):
            breakdown = ", ".join(f"{count} {status}" for status, count in counts.items() if count)
            lines.append(f"- `{name}` · {breakdown}")
    lines.extend(("", "## Failures and incomplete cases", ""))
    issues = [row for row in rows if row["status"] != CaseStatus.PASSED]
    for row in issues:
        name = f"{row['suite_id']}/{row['case_id']}"
        message = escape(" ".join(redact(row["message"]).split()))
        lines.append(f"- `{name}` · {row['status']} · {row['duration_seconds']:.3f} s" +
                     (f" · {message}" if message else ""))
    if not issues:
        lines.append("- None")
    return "\n".join(lines) + "\n"
