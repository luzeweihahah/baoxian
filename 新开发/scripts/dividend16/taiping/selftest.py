"""Validate disclosures, contract boundaries and all offered rate axes."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import module


def _assert_invalid(pid, root, request, updates):
    try:
        module.compute(pid, root, request | updates)
    except ValueError:
        return
    raise AssertionError((pid, "invalid request accepted", updates))


def _case_checks(pid, root, spec):
    request = spec["examples"][0]
    base = module.compute(pid, root, request)
    half = module.compute(pid, root, request | {"premium": request["premium"] / 2})
    zero = module.compute(pid, root, request | {"factor": 0})
    example = module._example(pid, root)
    expected = {
        year: [int(number) if number != "-" else number for number in row]
        for year, (_, row) in example.rows.items()
    }
    computed = {row[0]: row for row in base["rows"]}
    for year, row in expected.items():
        assert computed[year] == row, (pid, year, computed[year], row)
    assert base["headers"] == [list(header) for header in example.headers]
    assert base["basic_amount"] == 2 * half["basic_amount"]
    non_guaranteed = base["nonguaranteed"]
    for base_row, half_row, zero_row in zip(base["rows"], half["rows"], zero["rows"], strict=True):
        for i, (full_value, half_value, zero_value) in enumerate(zip(base_row, half_row, zero_row, strict=True)):
            if i >= 2 and isinstance(full_value, int) and isinstance(half_value, int):
                assert abs(full_value - 2 * half_value) <= 1, (pid, i, base_row, half_row)
            if i not in non_guaranteed:
                assert full_value == zero_value, (pid, i, base_row, zero_row)
    _assert_invalid(pid, root, request, {"age": 999})
    _assert_invalid(pid, root, request, {"age": -1})
    _assert_invalid(pid, root, request, {"term": "坏输入"})
    _assert_invalid(pid, root, request, {"pay": 2})
    _assert_invalid(pid, root, request, {"premium": 0})
    _assert_invalid(pid, root, request, {"premium": "nan"})
    _assert_invalid(pid, root, request, {"sex": "不适用"})
    _assert_invalid(pid, root, request, {"factor": 201})
    _assert_invalid(pid, root, request, {"factor": 2.5})
    _assert_invalid(pid, root, request, {"example": 1})
    if spec["distribution"] == "现金红利":
        cash = module.compute(pid, root, request | {"method": "cash"})
        interest0 = module.compute(pid, root, request | {"interest": 0})
        interest5 = module.compute(pid, root, request | {"interest": 0.05})
        assert cash["rows"] == interest0["rows"]
        assert cash["rows"][-1][-1] < interest5["rows"][-1][-1]
        assert cash["headers"] != base["headers"]
        assert all(row[-1] == 0 for row in zero["rows"])
        _assert_invalid(pid, root, request, {"method": "cash", "interest": 0})
        _assert_invalid(pid, root, request, {"interest": 1.01})
        _assert_invalid(pid, root, request, {"method": "addition"})
    else:
        for row in zero["rows"]:
            flow, cumulative, *totals = [row[i] for i in non_guaranteed]
            assert (flow, cumulative) == (0, 0)
            assert list(totals) == row[4:4 + len(totals)]
        _assert_invalid(pid, root, request, {"method": "cash"})
        _assert_invalid(pid, root, request, {"interest": 0})
    json.dumps(base, ensure_ascii=False, allow_nan=False)
    return len(expected) * len(base["headers"])


def _boundary_checks(root):
    quote = lambda pid, **updates: module.compute(pid, root, module.spec(pid, root)["examples"][0] | updates)

    pension = quote(module.PENSION)
    assert pension["rows"][18][4] == "-"
    assert pension["rows"][19][4:7] == [1660, 39840, 29400]
    assert pension["rows"][-1][1:7] == [106, "-", 30000, "-", 0, 0]
    monthly = quote(module.PENSION, frequency="monthly")
    assert monthly["rows"][19][4:7] == [141, None, None]
    assert monthly["rows"][20][4:7] == [1693, None, None]
    assert "按月领取" in monthly["gaps"]["20:6"]
    _assert_invalid(module.PENSION, root, module.spec(module.PENSION, root)["examples"][0], {"term": "55"})
    assert quote(module.PENSION, sex="female", term="55")["rows"][14][4] > 0

    caring = quote(module.CARING)
    assert caring["rows"][4][4:9] == [63200, 12640, 0, 1000000, 574240]
    assert caring["rows"][47][4:7] == [0, 12640, 1000000]
    assert caring["rows"][-1][5:9] == [12640, 0, 12640, 12640]
    assert quote(module.CARING, age=35)["rows"][30][6] == 1000000
    assert quote(module.CARING, age=36)["rows"][51][6] == 1000000

    traffic = quote(module.TRAFFIC)
    assert traffic["rows"][0][4:7] == [480000, 1300170, 56010]
    assert traffic["rows"][1][4] == 840000
    assert traffic["rows"][38][5] > 0 and traffic["rows"][39][5] == 0
    assert quote(module.TRAFFIC, premium=100_000_000)["rows"][0][5] == 20_000_000

    life = quote(module.LIFE)
    assert life["rows"][10][4] == 2400000
    assert life["rows"][11][4] == 2100000
    assert life["rows"][-1][1] == 106

    blessing = quote(module.BLESSING)
    assert blessing["rows"][3][4:6] == [0, 0]
    assert blessing["rows"][4][4:6] == [26460, 0]
    assert blessing["rows"][-1][4:8] == [0, 1500000, 1500000, 1500000]
    assert quote(module.BLESSING, pay=6)["rows"][5][2:4] == [300000, 1800000]


def run(root):
    results = {}
    for pid in module.PRODUCT_IDS:
        spec = module.spec(pid, root)
        exact_places = _case_checks(pid, root, spec)
        example = spec["examples"][0]
        calls = 0
        gaps = {}
        for axis in spec["axes"]:
            for method in spec["methods"]:
                request = example | axis | {"method": method["id"], "premium": 12345}
                result = module.compute(pid, root, request)
                years = (105 if pid in (module.CARING, module.BLESSING) else 106) - axis["age"]
                assert len(result["rows"]) == years
                assert result["rows"][-1][0:2] == [years, years + axis["age"]]
                assert result["rows"][axis["pay"] - 1][3] == 12345 * axis["pay"]
                for row in result["rows"]:
                    assert len(row) == len(result["headers"])
                    for index, value in enumerate(row):
                        if value is None:
                            assert f"{row[0]}:{index}" in result["gaps"]
                for gap in result["gaps"].values():
                    gaps[gap] = gaps.get(gap, 0) + 1
                calls += 1
        results[pid] = {
            "exact_disclosed_cells": exact_places,
            "rate_axes": len(spec["axes"]),
            "quote_requests": calls,
            "gaps_by_reason": gaps,
        }
    _boundary_checks(root)
    return {"material_root": str(root), "products": results, "boundary_checks": "passed"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("material_root", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.material_root.resolve()), ensure_ascii=False, indent=2))
