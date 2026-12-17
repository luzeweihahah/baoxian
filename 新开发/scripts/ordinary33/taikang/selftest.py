"""Development checks for the eleven ordinary-product candidates."""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from . import module


DEV = Path(__file__).resolve().parents[3]
ROOT = DEV / "verified-materials" / "acceptance-20261212"
REPORT = DEV / ".runtime" / "ordinary33" / "taikang" / "selftest.json"
COUNTS = {
    "529": 528, "530": 528, "532": 1928, "533": 688, "534": 802,
    "535": 152, "536": 152, "537": 608, "548": 1674, "549": 710, "555": 618,
}


def _valid_result(result):
    assert len(result["evidence"]) == len(result["headers"])
    assert set(result["gaps"]) == {
        f"{row[0]}:{index}" for row in result["rows"] for index, value in enumerate(row) if value is None
    }
    assert all(len(row) == len(result["headers"]) for row in result["rows"])
    assert [row[0] for row in result["rows"]] == list(range(1, len(result["rows"]) + 1))


def _view(result, year, header):
    column = next(i for i, h in enumerate(result["headers"]) if h[-1] == header)
    return result["rows"][year - 1][column]


def _round(number):
    return int(number.to_integral_value(rounding=ROUND_HALF_UP))


def _case_key(pid, conditions):
    if pid == "548":
        terms = {"计划一": "85", "计划二": "90", "计划三": "终身"}
        return terms[conditions["plan"]]
    if pid == "532":
        return conditions["pension_start_age"]
    return conditions.get("term", "终身").removesuffix("年")


def _cases_check(root, pid, info):
    path = root / "candidates" / pid / "brochure.semantics.json"
    blocks = json.loads(path.read_text(encoding="utf-8"))
    results = {ex["term"]: module.compute(pid, root, ex) for ex in info["examples"]}
    total_rows = total_cells = 0
    differences = []
    display_only = []
    for block in blocks:
        case = _case_key(pid, block["conditions"])
        result = results[case]
        _valid_result(result)
        assert result["headers"] == [name.split("/") for name in block["cols"]]
        assert result["basic_amount"] == int(block["conditions"]["basic_amount_yuan"])
        assert not result["gaps"]
        for row in block["rows"]:
            exp = [v if v in ("-", "") else int(v.replace(",", "")) for v in row]
            year = exp[0]
            actual = result["rows"][year - 1]
            for index, (left, right) in enumerate(zip(exp, actual, strict=True)):
                if left != right:
                    assert pid in {"529", "530"} and abs(left - right) == 1
                    differences.append({"row": year, "column": index, "published": left, "computed": right})
            total_rows += 1
            total_cells += len(row)
        display_only.extend([
            key for key, source in result["sources"].items()
            if source.get("display_only") and source["page"] == block["page"]
        ])
    return {
        "original_examples": len(results), "original_table_sections": len(blocks),
        "disclosed_rows": total_rows, "disclosed_cells": total_cells,
        "formula_exact_cells": total_cells - len(differences) - len(display_only),
        "within_one_yuan": differences, "disclosure_only_cells": display_only,
    }


def _grid_check(root, pid):
    rates = module._rates(root, pid)
    cash = module._cash(root, pid)
    assert len(rates) == COUNTS[pid]
    assert len(cash) == len(rates) - (20 if pid == "532" else 0)
    cash_gaps = 0
    calibrated_axes = 0
    for axis in rates:
        years = module._year_count(pid, axis)
        cash_axis = cash.get(axis, {})
        if not cash_axis:
            assert pid == "532" and axis.term == "first"
            cash_gaps += 1
        else:
            assert set(range(1, years + 1)) <= cash_axis.keys(), (pid, axis)
        basis = module._cash_basis_segments(root, pid, axis, cash)
        if cash_axis and (basis is None or basis):
            calibrated_axes += 1
    return {
        "valid_rate_axes": len(rates), "missing_exact_cash_axes": cash_gaps,
        "axes_with_annual_cash_basis_evidence": calibrated_axes,
    }


def _invalid(root, pid, example):
    tests = [
        {"sex": "unknown"}, {"age": -1}, {"age": 17.5}, {"age": 99}, {"pay": 2},
        {"term": "无效"}, {"premium": 0}, {"premium": "NaN"}, {"frequency": "weekly"},
    ]
    if pid == "533":
        tests.append({"pay": 3, "term": "15"})
    if pid == "532":
        tests.extend(({"sex": "male", "term": "55"}, {"age": 40, "term": "first"}))
    for override in tests:
        try:
            module.compute(pid, root, dict(example, **override))
        except ValueError:
            continue
        raise AssertionError((pid, override))
    return len(tests)


def _variation(root, pid, info):
    source = info["examples"][0]
    standard = module.compute(pid, root, source)
    more = module.compute(pid, root, dict(source, premium=source["premium"] * 3))
    _valid_result(more)
    assert abs(more["basic_amount"] - 3 * standard["basic_amount"]) <= 1
    assert more["premium"] == 3 * standard["premium"]

    change = next(axis for axis in info["axes"] if axis["term"] == source["term"] and axis["sex"] != source["sex"])
    changed = module.compute(pid, root, dict(source, **change))
    _valid_result(changed)
    if pid in module.RUIZHONG:
        assert any("未列计价单位" in reason for reason in changed["gaps"].values())
        same_segment = module.compute(pid, root, dict(source, age=source["age"] - 1))
        assert "1:" + str(len(same_segment["headers"]) - 1) not in same_segment["gaps"]
    else:
        assert not changed["gaps"]


def _check_boundaries(root, pid, info):
    scenario = info["examples"][0]
    if pid in {"529", "530", "534"}:
        near = module.compute(pid, root, dict(scenario, age=17))
        assert _view(near, 1, "身故或全残保险金") == scenario["premium"]
        assert _view(near, 2, "身故或全残保险金") == round(scenario["premium"] * 2 * 1.6)
        assert len(near["rows"]) == 88
    elif pid == "532":
        female = {"age": 59, "sex": "female", "pay": 5, "premium": 10000, "term": "first", "frequency": "annual"}
        first = module.compute(pid, root, female)
        assert _view(first, 1, "养老年金") == first["basic_amount"]
        assert len(first["gaps"]) == len(first["rows"]) * 2
        assert all("本年度现价" in reason for reason in first["gaps"].values())
        deferred = module.compute(pid, root, dict(female, term="65"))
        assert _view(deferred, 5, "养老年金") == "-"
        assert _view(deferred, 6, "养老年金") == deferred["basic_amount"]
        default = module.compute(pid, root, {k: v for k, v in female.items() if k != "frequency"})
        assert _view(default, 1, "养老年金") == _round(Decimal(first["basic_amount"]) * Decimal("0.085"))
    elif pid == "533":
        original = module.compute(pid, root, scenario)
        assert original["sources"]["10:6"]["display_only"]
        assert original["calculation_gaps"]["10:6"]
        changed = module.compute(pid, root, dict(scenario, premium=120000, pay=5, term="15"))
        assert _view(changed, 4, "年金") == 0
        assert _view(changed, 5, "年金") == changed["basic_amount"]
        assert _view(changed, 14, "年金") == changed["basic_amount"]
        assert _view(changed, 15, "年金") == 0
        assert _view(changed, 15, "满期金") == 600000
        assert _view(changed, 15, "身故或全残保险金") is None
    elif pid in {"535", "536"}:
        boundary = module.compute(pid, root, dict(scenario, age=40))
        assert _view(boundary, 1, "身故保险金") == 160000
        assert _view(boundary, 2, "身故保险金") == 140000
        assert _view(boundary, 6, "满期保险金") == boundary["basic_amount"]
        assert _view(boundary, 6, "退保金(现金价值)") == 0
    elif pid == "537":
        original = module.compute(pid, root, scenario)
        assert _view(original, 5, "年金") == "-"
        assert _view(original, 6, "年金") == original["basic_amount"]
        assert _view(original, 65, "身故或全残保险金") == _view(original, 65, "退保金(现金价值)") + original["basic_amount"]
    elif pid == "548":
        assert [s["term"] for s in info["examples"]] == ["85", "90", "终身"]
        for example in info["examples"]:
            term = example["term"]
            cover = 55 if term == "终身" else int(term) - 50
            annual = module.compute(pid, root, example)
            monthly = module.compute(pid, root, dict(example, frequency="monthly"))
            _valid_result(monthly)
            assert len(annual["rows"]) == len(monthly["rows"]) == cover
            rate = Decimal("0.0845") * Decimal(annual["basic_amount"])
            assert _view(annual, 9, "养老保险金") == 0
            assert _view(annual, 10, "养老保险金") == annual["basic_amount"]
            assert _view(monthly, 10, "养老保险金") == _round(rate)
            assert _view(monthly, 11, "养老保险金") == _round(12 * rate)
            assert _view(monthly, 11, "现金价值(退保金)") is None
            if term == "终身":
                assert _view(annual, 40, "现金价值(退保金)") > 0
                assert _view(monthly, 41, "现金价值(退保金)") == _view(annual, 41, "现金价值(退保金)") == 0
                assert _view(monthly, 41, "身故保险金") == 0
            else:
                assert _view(annual, cover, "满期保险金") == annual["basic_amount"]
                assert _view(annual, cover, "养老保险金") == 0
                assert _view(monthly, cover, "养老保险金") == _round(11 * rate)
        older = module.compute(pid, root, dict(scenario, sex="female", age=55, frequency="monthly"))
        assert _view(older, 1, "养老保险金") > 0
    elif pid == "549":
        older = module.compute(pid, root, dict(scenario, age=70))
        assert _view(older, 1, "养老保险金") == older["basic_amount"]
        monthly = module.compute(pid, root, dict(scenario, frequency="monthly"))
        assert _view(monthly, 29, "养老保险金") == 0
        assert _view(monthly, 30, "养老保险金") == _round(Decimal(monthly["basic_amount"]) * Decimal("0.0845"))
        assert _view(monthly, 30, "身故保险金") is None
    elif pid == "555":
        monthly = module.compute(pid, root, dict(scenario, frequency="monthly"))
        assert monthly["rows"][0][3] == 176
        assert monthly["rows"][1][3] == 2293
        assert monthly["rows"][3][3] == 6350
        assert monthly["rows"][1][4] is None


def _check_quotes(root, pid, info, directory):
    def norm(text):
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))

    found = set()
    for example in info["examples"]:
        for frequency in info.get("frequencies", [None]):
            result = module.compute(pid, root, dict(example, frequency=frequency))
            for citation in result["evidence"].values():
                kind, page, quote = citation["kind"], citation["page"], citation["quote"]
                if (kind, page, quote) in found:
                    continue
                document = (directory / f"{pid}-{kind}.txt").read_text(encoding="utf-8")
                segment = document.split("===== PAGE ")[page]
                assert norm(quote) in norm(segment), (pid, kind, page, quote)
                found.add((kind, page, quote))
    return len(found)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--material-root", type=Path, default=ROOT)
    parser.add_argument("--report", type=Path, default=REPORT)
    parser.add_argument("--text-root", type=Path)
    args = parser.parse_args()
    root = args.material_root.resolve()
    report = {
        "material_root": str(root),
        "inputs": [
            "originals/<pid>/{terms,brochure,rate,cash}.pdf",
            "candidates/<pid>/{brochure.semantics.json,cash.metadata.json,cash.rows.tsv.gz}",
            "rate-revision/<pid>/{rate.metadata.json,rate.rows.tsv.gz}",
        ],
        "products": {},
    }
    for pid in COUNTS:
        info = module.spec(pid, root)
        record = _grid_check(root, pid)
        record.update(_cases_check(root, pid, info))
        record["invalid_requests_rejected"] = _invalid(root, pid, info["examples"][0])
        _variation(root, pid, info)
        _check_boundaries(root, pid, info)
        record["notes"] = list(info["notes"])
        if record["within_one_yuan"]:
            record["notes"].append("以下单元与原案差1元，保留计算结果并随回执记录逐格差异。")
        if record["disclosure_only_cells"]:
            record["notes"].append("原案满期身故格为说明书原格展示，计算仍待满期给付前现金价值。")
        if args.text_root:
            record["verified_quote_locations"] = _check_quotes(root, pid, info, args.text_root)
        record["status"] = "passed"
        report["products"][pid] = record
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Ordinary products: {len(report['products'])} development checks passed. Report: {args.report}")


if __name__ == "__main__":
    main()
