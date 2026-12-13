"""Development checks for the bound cases and all published rate combinations."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from . import module as m


def _reject(pid, root, request, changes):
    try:
        m.compute(pid, root, request | changes)
    except ValueError:
        return
    raise AssertionError((pid, "accepted invalid input", changes))


def _check_cases(pid, root, spec):
    exact_cells = 0
    for case, request in zip(m._cases(pid, root), spec["examples"], strict=True):
        output = m.compute(pid, root, request)
        amount_key = "basic_amount" if pid == m.PREMIUM_BY_AMOUNT else "premium"
        doubled = m.compute(pid, root, request | {amount_key: request[amount_key] * 2})
        assert doubled["basic_amount"] == output["basic_amount"] * 2
        assert doubled["premium"] == output["premium"] * 2
        assert ["/".join(title) for title in output["headers"]] == case["cols"]
        for values in case["rows"]:
            expected = [int(x) if x.isdigit() else x for x in values]
            actual = output["rows"][expected[0] - 1]
            assert actual == expected, (pid, actual, expected)
            exact_cells += len(actual)
        for old, new in zip(output["rows"], doubled["rows"], strict=True):
            assert old[:2] == new[:2]
            for col, (value, scaled) in enumerate(zip(old[2:], new[2:], strict=True), 2):
                if isinstance(value, int):
                    if pid in m.TAIPING_LIFE and col == 5:
                        assert abs(min(int(m.ACCIDENT_CAP), 2 * value) - scaled) <= 1
                    else:
                        assert abs(2 * value - scaled) <= 1, (pid, old[0], col, value, scaled)
                else:
                    assert value == scaled
        for changes in (
            {"age": -1}, {"age": 999}, {"pay": 2}, {"term": "INVALID"}, {"sex": "invalid"},
            {amount_key: 0}, {amount_key: -10}, {amount_key: "NaN"}, {"frequency": "weekly"},
        ):
            _reject(pid, root, request, changes)
        json.dumps(output, ensure_ascii=False, allow_nan=False)
    return exact_cells


def _check_axes(pid, root, spec):
    count = 0
    absent = Counter()
    request = spec["examples"][0]
    for axis in spec["axes"]:
        cfg = request | axis
        for frequency in spec.get("frequencies", ["annual"]):
            output = m.compute(pid, root, cfg | {"frequency": frequency})
            year_count = output["rows"][-1][0]
            assert year_count == len(output["rows"])
            descriptor = spec["terms"][axis["term"]]
            age = axis["age"]
            if descriptor["kind"] == "fixed":
                assert year_count == descriptor["years"]
            elif descriptor["kind"] == "to_age":
                assert age + year_count == descriptor["age"]
            else:
                assert age + year_count == 106, (pid, axis, year_count)
            for year, row in enumerate(output["rows"], 1):
                assert row[:2] == [year, year + age]
                assert len(row) == len(output["headers"])
                for column, value in enumerate(row):
                    assert (value is None) == (f"{year}:{column}" in output["gaps"])
            absent.update(output["gaps"].values())
            count += 1
    return count, dict(absent)


def _boundary_checks(root):
    def quote(pid, **changes):
        request = m.spec(pid, root)["examples"][0]
        return m.compute(pid, root, request | changes)

    first = quote("509")
    assert first["rows"][-1][4:] == [42000, 35060, 0, 35060]
    assert len(quote("509", term="15", pay=5)["rows"]) == 15
    assert len(quote("509", term="20", pay=5)["rows"]) == 20
    _reject("509", root, m.spec("509", root)["examples"][0], {"term": "10", "pay": 5})

    pp = quote("522")
    assert pp["rows"][0][5] == 160000 and pp["rows"][1][5] == 280000
    assert pp["rows"][-1][4:] == [567500, 700000, 567500]
    assert quote("522", term="6", pay=1)["rows"][-1][4] > 0
    _reject("522", root, m.spec("522", root)["examples"][0], {"term": "6", "pay": 5})

    rp = quote("523", age=17)
    assert rp["rows"][0][5] == 160000
    assert quote("523", age=16)["rows"][0][5] == 100000
    assert quote("523", age=60)["rows"][0][5] == 140000
    assert quote("523", age=61)["rows"][0][5] == 120000

    for pid in ("524", "525"):
        young = quote(pid, age=16)["rows"][0]
        adult = quote(pid, age=17)["rows"][0]
        assert young[6] == "-" and young[7] == young[8] > 0
        assert adult[6] == adult[7] == adult[8]

    p = quote("527")
    assert p["rows"][18][4] == "-"
    assert p["rows"][19][4:] == [22300, 277700, 324800]
    assert p["rows"][20][6] == 0
    assert p["rows"][-1][4:] == ["-", 0, 0]
    monthly = quote("527", frequency="monthly")
    assert monthly["rows"][19][4:] == [1896, 298105, None]
    assert monthly["rows"][-1][4:] == [20851, 0, 0]
    assert "按月领取" in monthly["gaps"]["20:6"]
    assert quote("527", sex="female", term="58")["rows"][17][4] > 0
    _reject("527", root, m.spec("527", root)["examples"][0], {"term": "55"})

    taiping = quote("539")
    assert taiping["rows"][38][5] > 0 and taiping["rows"][39][5] == 0
    assert quote("539", premium=100_000_000)["rows"][0][5] == 20_000_000
    disaster = quote("540")
    assert disaster["rows"][28][5] > 0 and disaster["rows"][29][5] == 0
    assert quote("540", premium=100_000_000)["rows"][0][5] == 20_000_000

    annuity = quote("543", term="70")
    assert annuity["rows"][28][4] == "-"
    assert annuity["rows"][29][4] == annuity["basic_amount"]
    assert annuity["rows"][-1][5] == annuity["basic_amount"] + annuity["rows"][-1][3]
    monthly = quote("543", frequency="monthly")
    assert monthly["rows"][19][4:] == [1042, "-", None, None]
    assert monthly["rows"][-1][4:] == [11458, 312400, None, None]
    assert "按月领取" in monthly["gaps"]["20:7"]

    reverse = quote("544", basic_amount=2_000_000)
    assert reverse["premium"] == 88600
    assert reverse["rows"][0][4:] == [2000000, 2000000, 200000, 9800]
    assert reverse["rows"][9][6] == 200000 and reverse["rows"][10][6] == "-"

    fixed = quote("545", term="10", pay=5)
    assert fixed["rows"][-1][4] == fixed["basic_amount"] > 0
    assert fixed["rows"][-1][3] == fixed["premium"] * 5
    _reject("545", root, m.spec("545", root)["examples"][0], {"term": "5", "pay": 3})


def run(root):
    results = {}
    for pid in m.PRODUCT_IDS:
        spec = m.spec(pid, root)
        exact_cells = _check_cases(pid, root, spec)
        requests, gaps = _check_axes(pid, root, spec)
        results[pid] = {
            "status": "passed",
            "notes": spec["notes"],
            "cases": len(spec["examples"]),
            "exact_disclosed_cells": exact_cells,
            "rate_axes": len(spec["axes"]),
            "quote_requests": requests,
            "gaps_by_reason": gaps,
        }
    _boundary_checks(root)
    return {"material_root": str(root), "products": results, "boundary_checks": "passed"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("material_root", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.material_root.resolve()), ensure_ascii=False, indent=2))
