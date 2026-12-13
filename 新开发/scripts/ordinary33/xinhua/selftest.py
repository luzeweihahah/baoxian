"""同版候选自测。运行 python -m scripts.ordinary33.xinhua.selftest。"""

import argparse
import json
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from unittest.mock import patch

from . import module


COUNTS = {"515": 561, "516": 548, "517": 426, "518": 561, "531": 598, "546": 558,
          "547": 558, "550": 720, "551": 720, "553": 284, "556": 406}
EXAMPLE_COUNTS = {"531": 3}


def _reject(pid, root, case):
    try:
        module.compute(pid, root, case)
    except ValueError:
        return
    raise AssertionError(f"{pid} 接受了无效请求 {case}")


def _grid(result, years):
    headers, rows = result["headers"], result["rows"]
    assert [row[0] for row in rows] == list(range(1, years + 1))
    assert all(len(row) == len(headers) for row in rows)
    assert not result["gaps"], result["gaps"]
    assert set(result["evidence"]) == {str(index) for index in range(len(headers))}
    assert all(item["page"] > 0 and item["kind"] in {"cash", "rate", "terms", "brochure"}
               for item in result["evidence"].values())
    assert result["basic_amount_source"]["kind"] == "rate"


def _source_value(raw):
    raw = raw.replace(",", "")
    return int(raw) if raw.isdecimal() else raw


def _compare_brochures(pid, root, terms, product, examples, tables):
    count = 0
    for table in tables:
        case = module._example(table, terms)
        assert case in examples
        result = module.compute(pid, root, case)
        assert result["headers"] == [label.split("/") for label in table["cols"]]
        assert not result["gaps"]
        stated = table["conditions"].get("basic_amount_yuan")
        if stated is not None:
            assert Decimal(str(result["basic_amount"])) == Decimal(stated)
        for row in table["rows"]:
            expected = [_source_value(raw) for raw in row]
            actual = result["rows"][expected[0] - 1]
            assert actual == expected, (pid, table["page"], expected, actual)
            count += len(row)
        alternate = module.compute(pid, root, dict(case, premium=2 * case["premium"]))
        _grid(alternate, len(result["rows"]))
        assert Decimal(str(alternate["basic_amount"])) == 2 * Decimal(str(result["basic_amount"]))
        for first, second in zip(result["rows"], alternate["rows"]):
            for index, (nominal, changed) in enumerate(zip(first, second)):
                label = table["cols"][index]
                if index == 0 or "年龄" in label or isinstance(nominal, str):
                    assert nominal == changed
                else:
                    tolerance = 1
                    if product.traffic == "rail_air" and "客运列车" in label:
                        assert changed <= 20000000
                    assert abs(nominal * 2 - changed) <= tolerance, (pid, index, nominal, changed)
    return count


def _check_edges(root):
    request = dict(sex="male", age=17, pay=1, term="6", premium=10000)
    xin = module.compute("517", root, request)
    assert xin["rows"][0][4] == 10000 and xin["rows"][1][4] == 16000
    assert xin["rows"][-1][3] == xin["rows"][-1][5] == xin["basic_amount"]
    hua = module.compute("553", root, request)
    assert hua["rows"][0][4] == 16000
    assert hua["rows"][-1][3:] == [0, 0, hua["basic_amount"]]

    request = dict(sex="male", age=0, pay=3, term="终身", premium=10000)
    nursing = module.compute("546", root, request)
    assert nursing["rows"][4][4] == nursing["rows"][4][6] == "-"
    assert nursing["rows"][5][4] > 0 and nursing["rows"][5][6] > 0
    assert nursing["rows"][79][6] > 0 and nursing["rows"][80][6] == "-"
    assert nursing["rows"][-1][1] == 106

    rail = module.compute("515", root, dict(request, age=63, premium=20000000))
    assert rail["rows"][0][4] == 20000000 and rail["rows"][12][4] == 0
    agr = module.compute("556", root, request)
    raw = Decimal(agr["sources"]["1:7"]["raw"])
    expected = Decimal(str(agr["basic_amount"])) * raw / 1000
    assert agr["rows"][0][7] == int(expected.to_integral_value(rounding=ROUND_HALF_UP))


def _check_missing_cash(root):
    for pid, cash_column, death_column, expected in (("515", 5, 3, 160000), ("553", 3, 4, None)):
        request = module.spec(pid, root)["examples"][0]
        condition = module._condition(request)
        rates, cash, brochures = module._data(pid, root)
        altered = dict(cash[condition])
        altered[1] = replace(altered[1], raw="")
        with patch.object(module, "_data", return_value=(rates, {condition: altered}, brochures)):
            result = module.compute(pid, root, request)
        assert result["rows"][0][cash_column] is None and result["rows"][0][death_column] == expected
        assert "所选条件" in result["gaps"][f"1:{cash_column}"]
        assert bool(result["gaps"].get(f"1:{death_column}")) == (expected is None)


def run(root):
    report = {"material_root": str(root), "inputs": ["originals/<pid>/{brochure,terms,rate,cash}.pdf",
              "rate-revision/<pid>/rate.rows.tsv.gz", "candidates/<pid>/cash.rows.tsv.gz",
              "candidates/<pid>/brochure.semantics.json"], "products": {}}
    _check_edges(root)
    _check_missing_cash(root)
    for pid, product in module.PRODUCTS.items():
        spec = module.spec(pid, root)
        examples, axes, terms = spec["examples"], spec["axes"], spec["terms"]
        assert len(axes) == COUNTS[pid] and len(examples) == EXAMPLE_COUNTS.get(pid, 1)
        assert {tuple(axis) for axis in axes} == {("sex", "age", "pay", "term")}
        assert not spec.get("frequencies")
        _, _, brochures = module._data(pid, root)
        cells = _compare_brochures(pid, root, terms, product, examples, brochures)
        years_tested = 0
        for axis in axes:
            years = product.last_age - axis["age"] if axis["term"] == "终身" else terms[axis["term"]]["years"]
            result = module.compute(pid, root, dict(axis, premium=12345.67))
            _grid(result, years)
            years_tested += years
        example = examples[0]
        for change in (dict(age=-1), dict(age=106), dict(pay=2), dict(sex="unknown"), dict(term="99"),
                       dict(premium=0), dict(frequency="monthly")):
            _reject(pid, root, dict(example, **change))
        report["products"][pid] = dict(status="passed", notes=spec["notes"], axes=len(axes), annual_rows=years_tested,
                                        examples=len(examples), disclosed_cells=cells, variances=[])
    report["boundary_checks"] = ["两全满期给付及年龄系数", "护理未满6岁与80周岁关爱边界",
                                 "客运列车及航空额外给付上限", "农银现价保额分母", "现价缺失连带缺因"]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    project = Path(__file__).resolve().parents[3]
    parser.add_argument("--material-root", type=Path, default=project / "verified-materials" / "acceptance-20261212")
    parser.add_argument("--receipt", type=Path, default=project / ".runtime" / "ordinary33" / "xinhua" / "selftest.json")
    args = parser.parse_args()
    report = run(args.material_root.resolve())
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{len(report['products'])}款自测通过，回执 {args.receipt}")
