"""L4 command adapter and durable, redacted reports."""

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
from urllib.parse import urlsplit
from uuid import uuid4

from ..isolation import isolation_fingerprint, redact, validate_modes
from ..models import EvalSuiteSpec, ModelMode, ResourceMode
from ..runner import _git_identity, _json, _write
from .l4_ablation import (
    GOLD_DIR, SOUL_PATH, AblationBudget, Limits, Usage, load_gold, replay_answer, run_ablation,
)
from .l4_judge import HTTPJudge, Judge, RUBRIC, RUBRIC_VERSION, post_json


SUITE = EvalSuiteSpec("l4_agent", (ResourceMode.FROZEN, ResourceMode.ISOLATED_WRITE), tuple(ModelMode),
                     external_deps=("explicit answer adapter (optional)", "explicit Judge (optional)"),
                     tags=("l4",), deterministic_status=False)
_ANSWER_VERSIONS = ("hermes_revision", "tool_version", "seed_version", "index_version", "currency")


def _url(url, mode):
    target = urlsplit(url)
    if (target.scheme not in ("http", "https") or not target.hostname or
        target.username or target.password or target.query or target.fragment):
        raise ValueError("L4 model endpoint must be an explicit HTTP URL without credentials")
    local = target.hostname in ("127.0.0.1", "localhost", "::1")
    if mode != ModelMode.PROVIDER and not local:
        raise ValueError("L4 offline and loopback requests require a loopback endpoint")
    if not local and target.scheme != "https":
        raise ValueError("Remote L4 model endpoints require HTTPS")
    return url


def _budget(config):
    if not config:
        raise ValueError("L4 remote calls require --l4-budget with per_case and batch limits")
    return AblationBudget(Limits(**config["per_case"]), Limits(**config["batch"]), config["concurrency"])


def _prices(config):
    try:
        prices = tuple(Decimal(str(config[key])) for key in ("input_price_per_million", "output_price_per_million"))
    except InvalidOperation as exc:
        raise ValueError("Token prices must be decimal amounts") from exc
    if any(not item.is_finite() or item < 0 for item in prices):
        raise ValueError("Token prices must be finite and nonnegative")
    return prices


def _priced(input_tokens, output_tokens, prices):
    if any(type(value) is not int or value < 0 for value in (input_tokens, output_tokens)):
        raise ValueError("Reported input and output token usage must be nonnegative integers")
    return Usage(input_tokens + output_tokens,
                 (input_tokens * prices[0] + output_tokens * prices[1]) / 1_000_000)


def _http_judge(config, mode):
    if mode == ModelMode.REPLAY:
        raise ValueError("Configured HTTP Judge requires loopback or provider model mode")
    max_input = config["max_input_tokens"]
    max_output = config["max_output_tokens"]
    key = os.environ.get(config["api_key_env"])
    if mode == ModelMode.PROVIDER and not key:
        raise ValueError("Provider Judge API key is missing")
    client = HTTPJudge(base_url=_url(config["base_url"], mode), model=config["model"], api_key=key or "loopback",
                       max_output_tokens=max_output)
    prices = _prices(config)
    ceiling = _priced(max_input, max_output, prices)
    if max_input == 0:
        raise ValueError("Judge max_input_tokens must be positive")

    def invoke(backend, packet, meter):
        # Byte length, plus message framing, is a conservative input bound for byte-level tokenizers.
        if len(json.dumps(packet, ensure_ascii=False).encode()) + 512 > max_input:
            return meter.reject_case("judge_input_ceiling")

        def request(timeout):
            content, input_tokens, output_tokens = backend(packet, timeout)
            return content, _priced(input_tokens, output_tokens, prices)

        return json.loads(meter.call(ceiling, request))

    return Judge(client.request), invoke


def _http_answer(config, mode, soul_sha, isolation):
    endpoint = _url(config["endpoint"], ModelMode.LOOPBACK)
    key = os.environ.get(config["api_key_env"], "")
    if mode == ModelMode.PROVIDER and not key:
        raise ValueError("L4 answer adapter API key is missing")
    ceiling = _adapter_usage(config["request_ceiling"])
    if ceiling.tokens == 0:
        raise ValueError("L4 answer request_ceiling.tokens must be positive")

    def answer(case, arm, meter):
        variant = case.controls.get(arm)
        profile = "full_system" if variant or arm in ("scripts_on", "scripts_off") else arm
        payload = {
            "question": case.question, "case_id": case.case_id, "profile": profile,
            "model": config["model"], "sampling": config["sampling"],
            "evidence": case.evidence if case.layer == "shared_evidence" else [],
            "scripts_enabled": arm in ("scripts_on", "full_system") or bool(variant and variant["called"]),
            "script_override": variant["hits"] if variant else None,
            "soul_sha256": soul_sha if profile == "full_system" else None,
            "isolation_fingerprint": isolation_fingerprint(isolation),
            "ceilings": {"tokens": ceiling.tokens, "calls": ceiling.calls, "cost": str(ceiling.cost)},
        }

        def request(timeout):
            result = post_json(endpoint, payload | {"timeout_seconds": timeout}, timeout=timeout,
                               headers={"Authorization": f"Bearer {key}"} if key else {})
            if result["configuration"] != {
                name: payload[name] for name in ("profile", "soul_sha256", "scripts_enabled", "isolation_fingerprint")
            }:
                raise ValueError("L4 adapter did not apply the requested experimental configuration")
            return result["turn"], _adapter_usage(result["usage"])

        return meter.call(ceiling, request)

    return answer


def _adapter_usage(data):
    return Usage(tokens=data["tokens"], cost=data["cost"], calls=data["calls"])


def _metadata_config(config, keys):
    return {key: config[key] for key in keys if key in config}


def execute(*, output_dir, resource_mode, model_mode, isolation, provider_config, adapter_config,
            judge_enabled, judge_config, budget_config, tags=(), max_cases=None):
    mode, resources = ModelMode(model_mode), ResourceMode(resource_mode)
    isolation = validate_modes((SUITE,), resources, mode, isolation, provider_config)
    if mode == ModelMode.PROVIDER and (resources != ResourceMode.ISOLATED_WRITE or adapter_config):
        raise ValueError("Provider L4 requires isolated_write and an explicit L4 provider config")
    if adapter_config and mode != ModelMode.LOOPBACK:
        raise ValueError("--l4-adapter-config requires loopback model mode")
    if judge_config and not judge_enabled:
        raise ValueError("--judge-config requires --judge")
    if judge_enabled and not judge_config:
        raise ValueError("--judge requires --judge-config")
    if mode == ModelMode.PROVIDER:
        missing = [name for name in _ANSWER_VERSIONS
                   if not isinstance(provider_config.get(name), str) or not provider_config[name].strip()]
        if missing:
            raise ValueError("Missing L4 provider provenance: " + ", ".join(missing))
        if judge_enabled and judge_config.get("currency") != provider_config["currency"]:
            raise ValueError("L4 Judge and answer adapter must use the same pricing currency")
    live_answer = provider_config or adapter_config
    budget = _budget(budget_config) if live_answer or judge_enabled or budget_config else None
    judge, invoke = _http_judge(judge_config, mode) if judge_enabled else (Judge(), None)
    soul_sha = sha256(SOUL_PATH.read_bytes()).hexdigest()
    answer = _http_answer(live_answer, mode, soul_sha, isolation) if live_answer else replay_answer
    cases = tuple(case for case in load_gold() if not tags or
                  {"l4", "l4_agent", case.layer, case.case_id}.intersection(tags))
    if max_cases is not None:
        if max_cases < 1:
            raise ValueError("L4 --max-cases must be positive")
        cases = cases[:max_cases]
    if not cases:
        raise ValueError("No L4 gold cases matched")
    git_sha, dirty = _git_identity()
    run_id = uuid4().hex
    run_dir = output_dir / run_id
    meta = {
        "run_id": run_id, "suite_ids": ["l4_agent"], "created_at": datetime.now(UTC).isoformat(),
        "git_sha": git_sha, "dirty_fingerprint": dirty, "resource_mode": resources, "model_mode": mode,
        "answer_source": "bounded_http_adapter" if live_answer else "frozen_replay",
        "isolation_fingerprint": isolation_fingerprint(isolation),
        "cases": [case.case_id for case in cases], "soul_sha256": soul_sha,
        "rubric_version": RUBRIC_VERSION, "rubric_sha256": sha256(RUBRIC.encode()).hexdigest(),
        "fixture_sha256": {path.name: sha256(path.read_bytes()).hexdigest() for path in sorted(GOLD_DIR.glob("*.json"))},
        "budget": budget_config,
        "answer": _metadata_config(live_answer or {}, (
            "model", "sampling", "request_ceiling", *_ANSWER_VERSIONS,
        )),
        "judge": _metadata_config(judge_config or {}, (
            "model", "max_input_tokens", "max_output_tokens", "input_price_per_million",
            "output_price_per_million", "currency",
        )),
    }

    def on_plan(forecast):
        run_dir.mkdir(parents=True)
        _write(run_dir / "meta.json", _json(meta | {"forecast": forecast}) + "\n")

    report = run_ablation(cases, answer, judge=judge, judge_invoke=invoke, budget=budget, on_plan=on_plan)
    rows = report.pop("rows")
    if invoke:
        for row in rows:
            if reason := row.get("review", {}).get("reason"):
                row["review"]["reason"] = redact(reason)
    _write(run_dir / "cases.jsonl", "".join(_json(row) + "\n" for row in rows))
    _write(run_dir / "summary.json", _json(report) + "\n")
    _write(run_dir / "report.md", render_report(meta, report))
    return run_dir


def render_report(meta, report):
    lines = [f"# L4 evaluation {meta['run_id']}", "", f"Answers from `{meta['answer_source']}`.", "",
             "| Evidence layer / arm | Effective | Honest refusal | Erroneous | Coverage | Unavailable |",
             "| --- | ---: | ---: | ---: | ---: | ---: |"]
    for name, stats in report["groups"].items():
        if not stats["total"]:
            continue
        coverage = f"{stats['coverage']:.1%}" if stats["coverage"] is not None else "—"
        lines.append(f"| {name} | {stats['effective_answer']} | {stats['honest_refusal']} | "
                     f"{stats['erroneous_assertion']} | {coverage} | {stats['unavailable_ratio']:.1%} |")
    lines.extend(("", "## Script controls", ""))
    lines.extend(f"- {row['case_id']} / {row['variant']} · {row.get('script_state', row['status'])}"
                 for row in report["controls"])
    lines.extend(f"- {case_id} · business receipt {'matched' if matched else 'unavailable or changed'}"
                 for case_id, matched in report["control_receipt_matched"].items())
    lines.extend(("", "## Review and budget", ""))
    lines.extend(f"- {key} · {count}" for key, count in report["counts"].items())
    if report["stop_reason"]:
        lines.append(f"- Fuse · {report['stop_reason']}")
    lines.extend(("", "## Observed failure taxonomy", ""))
    observed = {key: count for key, count in report["taxonomy"]["observed"].items() if count}
    lines.extend(f"- {key} · {count}" for key, count in sorted(observed.items()))
    if not observed:
        lines.append("- None recorded.")
    return "\n".join(lines) + "\n"
