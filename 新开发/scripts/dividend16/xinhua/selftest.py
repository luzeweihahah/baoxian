"""六款产品的同版自测。运行 python -m scripts.dividend16.xinhua.selftest。"""

import argparse
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from . import module
from .module import PRODUCTS, compute, spec


COUNTS = {"519": 426, "520": 284, "521": 522, "526": 790, "552": 284, "554": 729}
DISCLOSED_VARIANCE = {"554": [{"year": 65, "column": 4, "disclosed": 778843, "computed": 778842}]}


def _reject(pid, root, request, message):
    try:
        compute(pid, root, request)
    except ValueError as error:
        assert message in str(error), error
    else:
        raise AssertionError(f"{pid} 接受了无效条件 {request}")


def _assert_grid(result, years):
    headers, rows = result["headers"], result["rows"]
    assert [row[0] for row in rows] == list(range(1, years + 1))
    assert all(len(row) == len(headers) for row in rows)
    assert not result["gaps"], result["gaps"]
    assert set(result["evidence"]) == {str(index) for index in range(len(headers))}
    assert all(source["page"] > 0 and source["kind"] in {"cash", "terms", "rate", "brochure"}
               for source in result["sources"].values())


def _disclosed_rows(result, brochure):
    assert result["headers"] == [column.split("/") for column in brochure["cols"]]
    differences = []
    for row in brochure["rows"]:
        year = int(row[0])
        generated = result["rows"][year - 1]
        for column, (actual, source) in enumerate(zip(generated, row)):
            expected = int(source or "0")
            if actual != expected:
                differences.append(dict(year=year, column=column, disclosed=expected, computed=actual))
    return differences


def _assert_calculations(pid, root, example, result):
    years = len(result["rows"])
    cash = compute(pid, root, dict(example, method="cash"))
    zero_interest = compute(pid, root, dict(example, interest=0))
    zero_dividend = compute(pid, root, dict(example, factor=0))
    doubled = compute(pid, root, dict(example, premium=2 * example["premium"], factor=75))
    for changed in (cash, zero_interest, zero_dividend, doubled):
        _assert_grid(changed, years)
    nonguaranteed = result["nonguaranteed"]
    assert nonguaranteed == cash["nonguaranteed"] == zero_interest["nonguaranteed"]
    annual, total = nonguaranteed
    assert "累计领取红利" in "/".join(cash["headers"][total])
    assert all(row[annual] == row[total] == 0 for row in zero_dividend["rows"])
    assert result["rows"][0][annual] == cash["rows"][0][annual] == zero_interest["rows"][0][annual]
    assert doubled["basic_amount"] == 2 * result["basic_amount"]
    assert doubled["rows"][0][1] == 2 * result["rows"][0][1]
    assert abs(doubled["rows"][0][annual] - 1.5 * result["rows"][0][annual]) <= 1
    for first, second, third in zip(cash["rows"], zero_interest["rows"], zero_dividend["rows"]):
        assert first[total] == second[total]
        assert all(first[column] == second[column] == third[column]
                   for column in range(len(first)) if column not in nonguaranteed)
    assert result["rows"][-1][total] > cash["rows"][-1][total]
    _reject(pid, root, dict(example, age=-1), "费率表")
    _reject(pid, root, dict(example, age=120), "费率表")
    _reject(pid, root, dict(example, term="3"), "费率表")
    _reject(pid, root, dict(example, sex="未知"), "费率表")
    _reject(pid, root, dict(example, pay=2), "费率表")
    _reject(pid, root, dict(example, factor=201), "红利假设")
    _reject(pid, root, dict(example, premium=0), "保险费")
    _reject(pid, root, dict(example, method="cash", interest=0), "不适用累积利率")
    _reject(pid, root, dict(example, method="paid_up"), "未约定")
    if pid != "554":
        _reject(pid, root, dict(example, method="offset"), "未约定")
        return
    _reject(pid, root, dict(example, method="offset", pay=1), "没有后续应交保费")
    offset = compute(pid, root, dict(example, method="offset", interest=0.10))
    _assert_grid(offset, years)
    rows = offset["rows"]
    annual, used, actual, retained, switched = offset["nonguaranteed"]
    pay_index = example["pay"] - 1
    assert rows[0][used] == 0 and rows[0][actual] == rows[0][1] and rows[0][retained] == rows[0][annual]
    assert rows[1][used] == rows[0][retained] and rows[1][actual] + rows[1][used] == rows[1][1]
    assert rows[pay_index - 1][switched] == 0 and rows[pay_index][retained] == 0
    assert rows[pay_index][switched] == rows[pay_index][annual]
    assert rows[pay_index + 1][used] == rows[pay_index + 1][actual] == rows[pay_index + 1][retained] == 0
    assert rows[pay_index + 1][switched] == rows[pay_index][switched] * 1.1 + rows[pay_index + 1][annual]


def _assert_maturity_and_age(root):
    child = dict(sex="female", age=17, pay=1, premium=10000, method="cash", factor=0, term="6")
    xin = compute("519", root, child)
    assert xin["rows"][0][4] == 10000 and xin["rows"][1][4] == 16000
    hua = compute("552", root, dict(child, term="5"))
    assert hua["rows"][0][4] == 16000
    assert hua["rows"][-1][3:6] == [hua["basic_amount"], 0, 0]
    xin_life = compute("521", root, dict(child, age=64, term="终身"))
    assert xin_life["rows"][10][4] > 0 and xin_life["rows"][11][4] == 0


def _assert_missing_cash(root):
    for pid, cash_column, expected_death in (("519", 6, None), ("521", 5, 160000)):
        request = spec(pid, root)["examples"][0]
        condition = module.Condition(request["sex"], request["age"], request["pay"], request["term"])
        rates, cash, brochures = module._materials(pid, root)
        affected = dict(cash[condition])
        affected[1] = replace(affected[1], value=None, raw="")
        with patch.object(module, "_materials", return_value=(rates, {condition: affected}, brochures)):
            result = compute(pid, root, request)
        death_column = 4 if pid == "519" else 3
        assert result["rows"][0][cash_column] is None
        assert result["rows"][0][death_column] == expected_death
        assert "同版现金价值表" in result["gaps"][f"1:{cash_column}"]
        assert bool(result["gaps"].get(f"1:{death_column}")) == (expected_death is None)
        assert result["rows"][1][cash_column] is not None


def run(root):
    report = {"material_root": str(root), "inputs": ["originals/<pid>/{brochure,terms,rate,cash}.pdf",
              "rate-revision/<pid>/rate.rows.tsv.gz", "candidates/<pid>/cash.rows.tsv.gz",
              "candidates/<pid>/brochure.semantics.json"], "products": {}}
    _assert_maturity_and_age(root)
    _assert_missing_cash(root)
    report["boundary_checks"] = ["等待期后及年龄分段", "满期互斥显示", "缺年末现金价值的逐格缺因"]
    for pid in PRODUCTS:
        product = spec(pid, root)
        example = product["examples"][0]
        assert product["default"] == "accumulate"
        brochure = json.loads((root / "candidates" / pid / "brochure.semantics.json").read_text("utf-8"))[0]
        native = compute(pid, root, example)
        differences = _disclosed_rows(native, brochure)
        assert differences == DISCLOSED_VARIANCE.get(pid, []), differences
        _assert_calculations(pid, root, example, native)
        assert len(product["axes"]) == COUNTS[pid]
        years_checked = 0
        for axis in product["axes"]:
            result = compute(pid, root, dict(axis, premium=12345.67, factor=125))
            years = 105 - axis["age"] if axis["term"] == "终身" else int(axis["term"])
            _assert_grid(result, years)
            assert result["basic_amount"] > 0
            years_checked += years
        report["products"][pid] = dict(axes=len(product["axes"]), years=years_checked,
            methods=[method["id"] for method in product["methods"]], disclosed_rows=len(brochure["rows"]),
            disclosed_cells=sum(len(row) for row in brochure["rows"]), variances=differences)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    project = Path(__file__).resolve().parents[3]
    parser.add_argument("--material-root", type=Path, default=project / "verified-materials" / "acceptance-20261212")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    report = run(args.material_root.resolve())
    output = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.receipt:
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        args.receipt.write_text(output, encoding="utf-8")
    print(output, end="")
