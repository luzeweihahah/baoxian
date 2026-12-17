"""Reproduce Taikang self-checks against the accepted disclosure materials.

Run from the development directory with:
python -B -X utf8 -m scripts.dividend16.taikang.selftest
"""

from __future__ import annotations

import argparse
import gzip
import json
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from unittest.mock import patch

from . import module

DEFAULT_ROOT = Path(__file__).resolve().parents[3] / "verified-materials" / "acceptance-20261212"
DEFAULT_REPORT = Path(__file__).resolve().parents[3] / ".runtime" / "dividend16" / "taikang" / "selftest.json"


def _value(result, year, *header):
    col = result["headers"].index(list(header))
    return result["rows"][year - 1][col]


def _gap(result, year, *header):
    col = result["headers"].index(list(header))
    return result["gaps"].get(f"{year}:{col}")


def _read_grid(path):
    with gzip.open(path, "rt", encoding="utf-8") as file:
        return [line.rstrip("\r\n").split("\t") for line in file]


def _disclosed_check(root, pid, example):
    disclosure = root / "candidates" / pid / "brochure.semantics.json"
    blocks = json.loads(disclosure.read_text(encoding="utf-8"))
    result = module.compute(pid, root, example)
    row_count = cell_count = 0
    assert not result["gaps"]
    for block in blocks:
        assert result["headers"] == [label.split("/") for label in block["cols"]]
        assert result["basic_amount"] == int(block["conditions"]["basic_amount_yuan"])
        for source in block["rows"]:
            year = int(source[0])
            assert result["rows"][year - 1] == list(map(int, source)), (pid, year)
            row_count += 1
            cell_count += len(source)
    return row_count, cell_count


def _axis_check(root, pid, axes):
    # Independently verify the complete annual cash and purchase grids beneath
    # all allowed combinations advertised by spec(), including their boundaries.
    names = {"male": "男", "female": "女"}
    cash_path = root / "candidates" / pid / "cash.rows.tsv.gz"
    rate_path = root / "rate-revision" / pid / "rate.rows.tsv.gz"
    cash = defaultdict(set)
    net = defaultdict(set)
    for kind, term, pay, age, sex, year, raw, *_ in _read_grid(cash_path):
        if raw:
            cash[kind, term, pay, age, sex].add(int(year))
    for kind, sex, age, pay, term, year, raw, *_ in _read_grid(rate_path):
        if kind == "paidup" and raw:
            assert Decimal(raw) > 0
            net[term, pay, age, sex].add(int(year))
    for axis in axes:
        term, pay, age, sex = axis["term"], str(axis["pay"]), str(axis["age"]), names[axis["sex"]]
        count = 105 - int(age) if term in {"终身", "105"} else int(term)
        expected = set(range(1, count + 1))
        assert expected <= cash["main", term, pay, age, sex], axis
        if pid in {"511", "513"}:
            assert expected <= cash["added", term, pay, age, sex], axis
            assert expected <= net[term, pay, age, sex], axis


def _validate_requests(root, pid, example):
    invalid = [
        {"sex": "unknown"}, {"age": -1}, {"age": 1.5}, {"age": 90}, {"pay": 2},
        {"term": "15"}, {"premium": 0}, {"premium": float("inf")}, {"method": "addition"},
        {"method": []}, {"factor": -1}, {"factor": 201}, {"factor": "NaN"}, {"example": 1},
        {"method": "cash", "interest": 0.02}, {"method": "accumulate", "interest": 1.1},
    ]
    if pid in {"511", "513"}:
        invalid.append({"method": "offset", "pay": 1})
        invalid.append({"age": 70, "pay": 20})
    for override in invalid:
        try:
            module.compute(pid, root, dict(example, **override))
        except ValueError:
            continue
        raise AssertionError((pid, override))
    return len(invalid)


def _zero_and_scale(root, pid, info):
    reference = info["examples"][0]
    axes = info["axes"]
    alternate = next(axis for axis in axes if axis["sex"] == "female" and axis["age"] == 55 and axis["pay"] == (1 if pid in {"510", "512"} else 10))
    alternate = dict(alternate, premium=18600, factor=100)
    method_count = 0
    for method in info["methods"]:
        method = method["id"]
        rich = module.compute(pid, root, dict(alternate, method=method))
        zero = module.compute(pid, root, dict(alternate, method=method, factor=0))
        assert not zero["gaps"], (pid, method)
        assert rich["headers"] == zero["headers"], (pid, method)
        guaranteed = set(range(len(zero["headers"]))) - set(zero["nonguaranteed"])
        for base, changed in zip(zero["rows"], rich["rows"], strict=True):
            assert all(base[col] == changed[col] for col in guaranteed), (pid, method, base)
        if method in {"cash", "accumulate", "paid_up"}:
            annual = ["当年度末红利", "红利利益演示"]
            assert all(row[zero["headers"].index(annual)] == 0 for row in zero["rows"])
        method_count += 1
    base = module.compute(pid, root, dict(reference, factor=100))
    double = module.compute(pid, root, dict(reference, premium=reference["premium"] * 2, factor=100))
    assert double["basic_amount"] == 2 * base["basic_amount"]
    assert _value(double, 1, "当年度末红利", "红利利益演示") == 2 * _value(base, 1, "当年度末红利", "红利利益演示")
    assert double["rows"][0][2:4] == [reference["premium"] * 2] * 2
    return method_count


def _check_endowment(root, pid, scenario):
    example = dict(scenario, age=39, sex="female", term="6", premium=12000, factor=50)
    result = module.compute(pid, root, example)
    assert len(result["rows"]) == 6
    assert [_value(result, y, "当年度末身故给付") for y in range(1, 7)] == [19200, 19200, 16800, 16800, 16800, 16800]
    assert _value(result, 5, "当年度末生存给付") == 0
    assert _value(result, 6, "当年度末生存给付") == result["basic_amount"]
    assert _value(result, 6, "当年度末退保金") == result["basic_amount"]
    assert not result["gaps"]


def _check_whole_life(root, pid, scenario):
    original = module.compute(pid, root, scenario)
    short_pay = module.compute(pid, root, dict(scenario, pay=3))
    long_pay = module.compute(pid, root, dict(scenario, pay=10))
    assert [row[5] for row in short_pay["rows"][:3]] == [row[5] for row in original["rows"][:3]]
    for changed, year, numerator, denominator in ((short_pay, 4, 3, 4), (short_pay, 5, 3, 5), (long_pay, 6, 6, 5)):
        expected = Decimal(original["rows"][year - 1][5]) * numerator / denominator
        assert changed["rows"][year - 1][5] == int(expected.quantize(Decimal(1), rounding=ROUND_HALF_UP))

    no_interest = module.compute(pid, root, dict(scenario, method="accumulate"))
    assert _value(no_interest, 1, "当年度末累积红利") > 0
    assert _value(no_interest, 2, "当年度末累积红利") is None
    assert "累积年利率" in _gap(no_interest, 2, "当年度末累积红利")
    at_zero_interest = module.compute(pid, root, dict(scenario, method="accumulate", interest=0))
    assert _value(at_zero_interest, 2, "当年度末累积红利") == sum(row[5] for row in at_zero_interest["rows"][:2])
    assert not at_zero_interest["gaps"]

    offset = module.compute(pid, root, dict(scenario, method="offset", interest=0.02))
    assert _value(offset, 1, "当年度抵交保费") == 0
    assert _value(offset, 2, "当年度抵交保费") == offset["rows"][0][5]
    assert _value(offset, 2, "当年度实付保险费") == 10000 - offset["rows"][0][5]
    assert _value(offset, 5, "当年度末抵交留存或累息余额") == offset["rows"][4][5]
    assert _value(offset, 6, "当年度抵交保费") == 0
    assert _value(offset, 6, "当年度末抵交留存或累息余额") > offset["rows"][5][5]
    assert not offset["gaps"]
    with patch.object(module, "_projected_dividend", return_value=(Decimal(20000), None)):
        stress = module.compute(pid, root, dict(scenario, method="offset", interest=0.02))
        assert _value(stress, 2, "当年度末抵交留存或累息余额") == 30000
        assert _value(stress, 6, "当年度末抵交留存或累息余额") == 81200

    added = module.compute(pid, root, dict(scenario, method="paid_up"))
    add_col = added["headers"].index(["交清增额", "当年度新增基本保险金额"])
    cash_col = added["headers"].index(["交清增额", "当年度末现金价值"])
    rates = added["sources"]
    purchase = rates[f"1:{add_col}"]
    valuation = rates[f"1:{cash_col}"]
    new_amount = Decimal(added["rows"][0][5]) * purchase["basis"] / Decimal(purchase["raw"])
    cash = new_amount * Decimal(valuation["raw"]) / valuation["basis"]
    assert added["rows"][0][add_col] == int(new_amount.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    assert added["rows"][0][cash_col] == int(cash.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    assert _value(added, 1, "交清增额", "当年度末身故或者全残给付") == added["rows"][0][cash_col]
    assert _value(added, 6, "含交清增额", "当年度末退保金") >= added["rows"][5][9]
    with patch.object(module, "_paidup_rates", return_value={}):
        missing = module.compute(pid, root, dict(scenario, method="paid_up"))
        assert _value(missing, 1, "交清增额", "当年度新增基本保险金额") is None
        assert "净费率" in _gap(missing, 1, "交清增额", "当年度新增基本保险金额")
        assert _value(missing, 1, "含交清增额", "当年度末退保金") is None
        assert missing["rows"][0][8] == added["rows"][0][8]
    with patch.object(module, "_cash_rates", return_value={}):
        missing = module.compute(pid, root, dict(scenario, method="paid_up"))
        assert _value(missing, 1, "交清增额", "当年度新增基本保险金额") == added["rows"][0][add_col]
        assert "增额现价值" in _gap(missing, 1, "交清增额", "当年度末现金价值")


def _check_pension(root, scenario):
    pid = "514"
    result = module.compute(pid, root, scenario)
    basic = result["basic_amount"]
    survival = "当年度末生存给付"
    remaining = "保证给付期内身故一次性给付"
    death = "当年度末身故给付"
    assert _value(result, 4, survival) == 0
    assert _value(result, 5, survival) == basic
    assert _value(result, 25, survival) == basic
    assert _value(result, 25, death) == 50000
    assert _value(result, 26, death) == 0
    assert _value(result, 25, remaining) == 0
    assert _value(result, 26, remaining) == 24 * basic
    assert _value(result, 49, remaining) == basic
    assert _value(result, 49, "当年度末退保金") == 0
    assert _value(result, 50, remaining) == 0
    for age in (59, 60, 64, 65):
        result = module.compute(pid, root, dict(scenario, age=age))
        assert len(result["rows"]) == 105 - age
        assert not result["gaps"]
        if age in (59, 60):
            assert _value(result, 4, survival) == 0
            assert _value(result, 5, survival) == result["basic_amount"]
            assert _value(result, 5, remaining) == 0
            assert (_value(result, 6, death) == 50000) == (age == 59)
        if age == 65:
            assert any("犹豫期结束次日" in note for note in result["notes"])
            assert _value(result, 1, death) == 0
            assert _value(result, 1, survival) == result["basic_amount"]
            assert _value(result, 1, remaining) == 24 * result["basic_amount"]
            assert _value(result, 24, "当年度末退保金") == 0
            assert _value(result, 25, remaining) == 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--material-root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    args = parser.parse_args()
    root = args.material_root.resolve()
    receipts = {
        "material_root": str(root),
        "materials": ["originals/<pid>/{terms,brochure,cash,rate}.pdf (rule and basis review)",
                      "candidates/<pid>/brochure.semantics.json", "candidates/<pid>/cash.rows.tsv.gz",
                      "candidates/<pid>/cash.metadata.json", "rate-revision/<pid>/rate.rows.tsv.gz",
                      "rate-revision/<pid>/rate.metadata.json"],
        "products": {},
    }
    wanted_axes = {"510": 284, "511": 762, "512": 284, "513": 762, "514": 702}
    for pid, count in wanted_axes.items():
        info = module.spec(pid, root)
        scenario = info["examples"][0]
        assert len(info["axes"]) == count
        _axis_check(root, pid, info["axes"])
        row_count, cell_count = _disclosed_check(root, pid, scenario)
        modes = _zero_and_scale(root, pid, info)
        rejected = _validate_requests(root, pid, scenario)
        if pid in {"510", "512"}:
            _check_endowment(root, pid, scenario)
        elif pid in {"511", "513"}:
            _check_whole_life(root, pid, scenario)
        else:
            _check_pension(root, scenario)
        receipts["products"][pid] = {
            "valid_combinations": count, "matched_disclosed_rows": row_count,
            "matched_disclosed_cells": cell_count, "tested_dividend_methods": modes,
            "invalid_inputs_rejected": rejected, "status": "passed",
        }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(receipts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Taikang: {len(wanted_axes)} products passed. Report: {args.report}")


if __name__ == "__main__":
    main()
