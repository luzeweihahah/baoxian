"""产品规则接入：建表、验算、映射清单和人工复核报告。"""
from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

from . import extract, templates


def _write_csv(path: Path, axes: list[str], rows: list[tuple]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerow([*axes, "value"])
        for row in rows:
            writer.writerow(row)


def prepare(draft: str | Path, spec: dict) -> dict:
    draft = Path(draft)
    rate_layout = extract.load_layout(draft / "layout_rate.json")
    cash_layout = extract.load_layout(draft / "layout_cash.json")
    rate_rows, rate_manifest = extract.extract_rate(rate_layout, spec)
    cash_rows, cash_manifest = extract.extract_cash(cash_layout, spec)

    period_input = spec.get("period_input", True)
    rate_axes = (["insurance_period"] if period_input else []) + \
        ["sex", "entry_age", "payment_years"]
    cash_axes = (["insurance_period"] if period_input else []) + \
        ["sex", "payment_years", "entry_age", "policy_year"]
    rate_csv = []
    for (period, sex, age, pay), value in sorted(rate_rows.items()):
        row = ([period] if period_input else []) + [sex, age, pay, value]
        rate_csv.append(tuple(row))
    cash_csv = []
    for (period, sex, pay, age, year), value in sorted(cash_rows.items()):
        row = ([period] if period_input else []) + [sex, pay, age, year, value]
        cash_csv.append(tuple(row))
    _write_csv(draft / "tables" / "premium_rate.csv", rate_axes, rate_csv)
    _write_csv(draft / "tables" / "cash_value.csv", cash_axes, cash_csv)

    product = templates.build_product(spec, rate_rows, cash_rows)
    ages_by_sex = defaultdict(set)
    for (period, sex, pay, age, year) in cash_rows:
        ages_by_sex[sex].add(age)
    if ages_by_sex:
        product["constraints"]["entry_age_by_sex"] = {
            sex: {"min": min(ages), "max": max(ages)}
            for sex, ages in sorted(ages_by_sex.items())
        }
        all_ages = [age for ages in ages_by_sex.values() for age in ages]
        product["inputs"]["entry_age"]["min"] = min(all_ages)
        product["inputs"]["entry_age"]["max"] = max(all_ages)
    if period_input:
        available = defaultdict(set)
        for (period, sex, pay, age, year) in cash_rows:
            available[period].add(pay)
        product["constraints"]["payment_years_by_period"] = {
            str(period): sorted(pays) for period, pays in sorted(available.items())
        }
        product["inputs"]["payment_years"]["options"] = sorted(
            {pay for pays in available.values() for pay in pays})
    product["sources"] = spec.get("sources", [])
    product["notes"] = spec.get("notes", [])
    formulas = templates.build_formulas(spec)
    (draft / "product.json").write_text(
        json.dumps(product, ensure_ascii=False, indent=2), encoding="utf-8")
    (draft / "formulas.json").write_text(
        json.dumps(formulas, ensure_ascii=False, indent=2), encoding="utf-8")

    issues = []
    cash_keys = {(p, s, a, y) for (p, s, y, a, _) in cash_rows}
    missing_rate = sorted(k for k in cash_keys if k not in rate_rows)
    if missing_rate:
        issues.append({"level": "blocking", "code": "missing_rate",
                       "message": f"现价组合缺费率 {len(missing_rate)} 个，示例 {missing_rate[:3]}"})
    if not spec.get("formula_params"):
        issues.append({"level": "blocking", "code": "formula_params_missing",
                       "message": "formula_params 为空，需人工确认身故/满期/等待期参数"})
    if not spec.get("demo_cases"):
        issues.append({"level": "warning", "code": "demo_missing",
                       "message": "未提供官方演示点，验算只有全表复现"})

    verification = None
    if not any(i["level"] == "blocking" for i in issues):
        verification = verify(draft, spec)
        if verification["summary"]["status"] != "passed":
            issues.append({"level": "blocking", "code": "verification_failed",
                           "message": f"验算未通过，差异 {verification['summary']['mismatches']} 项"})

    mapping = {
        "product": {k: spec.get(k) for k in ("product_id", "rule_key", "product_name",
                                             "company", "profile", "version")},
        "status": "blocked" if any(i["level"] == "blocking" for i in issues) else "review",
        "basis": {"rate": spec["rate_basis"], "cash_value": spec["cash_basis"]},
        "periods": spec["periods"],
        "payment_years": spec["payment_years"],
        "entry_age": spec["entry_age"],
        "rate_tables": rate_manifest,
        "cash_tables": cash_manifest,
        "coverage": _coverage(cash_manifest),
        "formula_params": spec.get("formula_params"),
        "demo_cases": len(spec.get("demo_cases") or []),
        "issues": issues,
    }
    (draft / "mapping.json").write_text(
        json.dumps(mapping, ensure_ascii=False, indent=2), encoding="utf-8")
    (draft / "issues.json").write_text(
        json.dumps(issues, ensure_ascii=False, indent=2), encoding="utf-8")
    product_disk = json.loads((draft / "product.json").read_text(encoding="utf-8"))
    product_disk["status"] = mapping["status"]
    (draft / "product.json").write_text(
        json.dumps(product_disk, ensure_ascii=False, indent=2), encoding="utf-8")
    (draft / "review.md").write_text(
        _review_markdown(spec, mapping, verification, issues), encoding="utf-8")
    return {"product": product, "mapping": mapping, "verification": verification,
            "issues": issues, "artifact_sha256": artifact_hash(draft)}


def _coverage(cash_manifest: list[dict]) -> list[dict]:
    grouped = defaultdict(list)
    for item in cash_manifest:
        if item.get("skipped") or "ages" not in item:
            continue
        grouped[(item["period"], item["sex"])].append(item)
    out = []
    for (period, sex), items in sorted(grouped.items()):
        out.append({
            "period": period,
            "sex": sex,
            "pay_years": sorted({i["pay_years"] for i in items}),
            "ages": [min(i["ages"][0] for i in items), max(i["ages"][1] for i in items)],
            "years": max(i["years"] for i in items),
            "cells": sum(i["cells"] for i in items),
        })
    return out


def verify(draft: str | Path, spec: dict) -> dict:
    from baoxian_api.calculation import Calculator

    draft = Path(draft)
    calc = Calculator(draft)
    product = calc.product
    period_input = spec.get("period_input", True)
    rate_path = draft / "tables" / "premium_rate.csv"
    cash_path = draft / "tables" / "cash_value.csv"
    rate, cash = {}, {}
    with rate_path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            key = (int(row["insurance_period"]) if period_input else 0,
                   row["sex"], int(row["entry_age"]), int(row["payment_years"]))
            rate[key] = int(row["value"])
    with cash_path.open(newline="", encoding="utf-8") as stream:
        for row in csv.DictReader(stream):
            key = (int(row["insurance_period"]) if period_input else 0,
                   row["sex"], int(row["payment_years"]), int(row["entry_age"]),
                   int(row["policy_year"]))
            cash[key] = int(row["value"])

    periods = {int(k): v for k, v in spec["periods"].items()}
    fixed_period = spec.get("fixed_period") or int(next(iter(periods)))
    combos = defaultdict(dict)
    for (period, sex, pay, age, year), value in cash.items():
        combos[(period, sex, pay, age)][year] = value

    mismatches = []
    mismatch_total = 0
    counts = Counter()

    def check(ok, message):
        nonlocal mismatch_total
        if not ok:
            mismatch_total += 1
            if len(mismatches) < 20:
                mismatches.append(message)

    def expected_values(period, sex, pay, age, year, rate_value, factor, last):
        rate_basis = spec["rate_basis"]
        cash_basis = spec["cash_basis"]
        if rate_basis["kind"] == "sum_assured":
            premium = rate_value
            base = Fraction(rate_basis["amount"])
        else:
            premium = Fraction(rate_basis["amount"])
            base = Fraction(rate_value)
        if cash_basis["kind"] == "sum_assured":
            cv = Fraction(factor) * base / Fraction(cash_basis["amount"])
        else:
            cv = Fraction(factor) * premium / Fraction(cash_basis["amount"])
        cum = premium * min(year, pay)
        params = spec["formula_params"]
        age = age + year - 1
        death = None
        for band in params["death"].get("bands", []):
            if age < int(band["lt"]):
                death = _death_value(band, cum, cv, params["death"])
                break
        if death is None:
            death = _death_value({"rate": params["death"].get("otherwise", "1.2")},
                                 cum, cv, params["death"])
        maturity_params = params.get("maturity") or {"type": "none"}
        if year != last:
            maturity = 0
        elif maturity_params["type"] == "base_plus_cum":
            maturity = base + cum
        elif maturity_params["type"] == "cum_times_rate":
            maturity = cum * Fraction(maturity_params.get("rate", "1.0"))
        elif maturity_params["type"] == "base":
            maturity = base
        else:
            maturity = 0
        expected = {
            "base_amount": base,
            "cash_value": cv,
            "cumulative_premium": cum,
            "death_benefit": death,
            "maturity_benefit": maturity,
            "surrender_value": cv,
        }
        survival = params.get("survival")
        if survival:
            effective_period = period if period in periods else fixed_period
            rate = Fraction((survival.get("rate_by_period") or {}).get(
                str(effective_period), survival.get("default_rate", "0.02")))
            start = int(survival.get("start_year", 6))
            expected["annual_survival_benefit"] = (
                premium * rate if start <= year < last else 0)
        return expected

    for (period, sex, pay, age), series in sorted(combos.items()):
        rate_value = rate.get((period, sex, age, pay))
        if rate_value is None:
            check(False, f"缺费率 {period}/{sex}/{pay}/{age}")
            continue
        definition = periods.get(period) or periods[fixed_period]
        last = int(definition.get("years") or (int(definition["to_age"]) - age))
        inputs = {"sex": sex, "entry_age": age, "payment_years": pay,
                  "annual_premium": str(rate_value if spec["rate_basis"]["kind"] == "sum_assured"
                                        else spec["rate_basis"]["amount"])}
        if period_input:
            inputs["insurance_period"] = period
        result = calc.quote(inputs, end_year=last)
        counts["combos"] += 1
        for year in range(1, last + 1):
            want = expected_values(period, sex, pay, age, year,
                                   rate_value, series[year], last)
            for metric, expected in want.items():
                counts["metric"] += 1
                actual = Fraction(result["metrics"][metric][year - 1]["exact"])
                if actual == Fraction(expected):
                    counts["metric_ok"] += 1
                else:
                    check(False, f"{metric} {period}/{sex}/{pay}/{age}/{year}: "
                                 f"{actual} != {expected}")

    demo_counts = Counter()
    for case in spec.get("demo_cases") or []:
        result = calc.quote(case["inputs"])
        tolerance = Fraction(str(case.get("tolerance", 0.5)))
        for metric, points in (case.get("expect") or {}).items():
            for year, expected in points.items():
                demo_counts["checked"] += 1
                actual = Fraction(result["metrics"][metric][int(year) - 1]["exact"])
                if abs(actual - Fraction(str(expected))) <= tolerance:
                    demo_counts["matched"] += 1
                else:
                    check(False, f"演示 {metric} 年{year}: {actual} != {expected}")

    passed = (counts["metric"] > 0 and counts["metric_ok"] == counts["metric"]
              and demo_counts["matched"] == demo_counts["checked"] and mismatch_total == 0)
    report = {
        "product_code": spec["rule_key"],
        "product_name": spec.get("product_name", ""),
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "baseline": spec.get("baseline", ""),
        "summary": {
            "combos": counts["combos"],
            "metrics": {"checked": counts["metric"], "matched": counts["metric_ok"]},
            "official_demo": {"checked": demo_counts["checked"],
                              "matched": demo_counts["matched"]},
            "mismatches": mismatch_total,
            "status": "passed" if passed else "failed",
        },
        "mismatch_details": mismatches,
    }
    (draft / "verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _death_value(band, cum, cv, params):
    if band.get("mode") == "max_cum_cv":
        return max(cum, cv)
    rate = Fraction(band.get("rate", params.get("otherwise", "1.2")))
    value = cum * rate
    return max(value, cv) if params.get("max_with_cv", True) else value


def artifact_hash(draft: str | Path) -> str:
    draft = Path(draft)
    digest = hashlib.sha256()
    for name in ("product.json", "formulas.json", "verification.json"):
        path = draft / name
        if path.is_file():
            digest.update(name.encode())
            digest.update(path.read_bytes())
    for path in sorted((draft / "tables").glob("*.csv")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _review_markdown(spec, mapping, verification, issues) -> str:
    lines = [
        f"# 规则接入复核 · {spec.get('product_name', '')}",
        "",
        f"- 产品编号：`{spec.get('rule_key', '')}`",
        f"- profile：`{spec.get('profile', '')}`",
        f"- 状态：`{mapping.get('status', 'review')}`",
        f"- 人工确认：公式参数、覆盖范围、阻塞项",
        "",
        "## 1. 覆盖矩阵",
        "",
        "| 期间 | 性别 | 交费期 | 年龄 | 最大年度 | 格数 |",
        "|---|---|---|---|---|---|",
    ]
    for item in mapping["coverage"]:
        lines.append(f"| {item['period']} | {item['sex']} | {item['pay_years']} | "
                     f"{item['ages'][0]}–{item['ages'][1]} | {item['years']} | {item['cells']} |")
    lines += ["", "## 2. 公式参数（需人工确认）", ""]
    lines.append("```json")
    lines.append(json.dumps(spec.get("formula_params"), ensure_ascii=False, indent=2))
    lines.append("```")
    lines += ["", "## 3. 验算", ""]
    if verification:
        lines.append("```json")
        lines.append(json.dumps(verification["summary"], ensure_ascii=False, indent=2))
        lines.append("```")
    else:
        lines.append("未执行（存在阻塞项）。")
    lines += ["", "## 4. 问题", ""]
    if issues:
        for issue in issues:
            lines.append(f"- [{issue['level']}] {issue['code']}：{issue['message']}")
    else:
        lines.append("- 无")
    lines += ["", "## 5. 人工确认", "",
              "- [ ] 期间/交费/性别/年龄覆盖与条款一致",
              "- [ ] 身故分段、满期公式、等待期与条款一致",
              "- [ ] 无阻塞项或已明确接受范围",
              "- [ ] 验算通过，允许入库"]
    return "\n".join(lines) + "\n"
