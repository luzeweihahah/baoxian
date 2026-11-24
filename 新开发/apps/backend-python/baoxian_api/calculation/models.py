"""规则文件加载与结构校验。"""

from __future__ import annotations

import json
from pathlib import Path


class RulesError(ValueError):
    """规则文件缺失或结构不合法。"""


NODE_KEYS = ("input", "num", "ref", "lookup", "op")


def _read(path: Path) -> dict:
    if not path.is_file():
        raise RulesError(f"rules_file_missing:{path.name}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RulesError(f"rules_file_invalid_json:{path.name}") from exc


def _walk(node, metrics, tables, inputs, where):
    """递归检查表达式节点引用的名称都存在。"""
    if not isinstance(node, dict):
        raise RulesError(f"expression_node_invalid:{where}")
    present = [k for k in NODE_KEYS if k in node]
    if len(present) != 1:
        raise RulesError(f"expression_node_ambiguous:{where}")
    kind = present[0]
    if kind == "input":
        if node["input"] not in inputs:
            raise RulesError(f"unknown_input:{node['input']}:{where}")
    elif kind == "ref":
        if node["ref"] not in metrics:
            raise RulesError(f"unknown_metric_ref:{node['ref']}:{where}")
    elif kind == "lookup":
        if node["lookup"] not in tables:
            raise RulesError(f"unknown_table:{node['lookup']}:{where}")
    elif kind == "num":
        try:
            float(node["num"])
        except (TypeError, ValueError) as exc:
            raise RulesError(f"invalid_number:{node['num']}:{where}") from exc
    else:
        op = node.get("op")
        if op == "piecewise":
            branches = node.get("branches") or []
            if not branches:
                raise RulesError(f"piecewise_requires_branches:{where}")
            for branch in branches:
                _walk(branch.get("when"), metrics, tables, inputs, where + ".when")
                _walk(branch.get("then"), metrics, tables, inputs, where + ".then")
            _walk(node.get("otherwise"), metrics, tables, inputs, where + ".otherwise")
            return
        if op not in ("add", "subtract", "multiply", "divide", "min", "max", "all", "any",
                      "lt", "le", "gt", "ge", "eq", "ne"):
            raise RulesError(f"unknown_operator:{op}:{where}")
        args = node.get("args")
        if not isinstance(args, list) or not args:
            raise RulesError(f"operator_requires_args:{op}:{where}")
        for index, arg in enumerate(args):
            _walk(arg, metrics, tables, inputs, f"{where}.{index}")


def validate_rules(product: dict, formulas: dict, base: str | Path) -> None:
    """校验规则结构；base 用于解析参数表文件的相对路径。"""
    base = Path(base)

    if product.get("product_code") != formulas.get("product_code"):
        raise RulesError("product_code_mismatch")

    inputs = product.get("inputs") or {}
    tables = product.get("tables") or {}
    metrics = (formulas.get("metrics") or {})

    if not inputs or not tables or not metrics:
        raise RulesError("rules_section_missing")

    for name, spec in tables.items():
        if not (base / spec["file"]).is_file():
            raise RulesError(f"table_file_missing:{name}")
        if not spec.get("axes"):
            raise RulesError(f"table_axes_missing:{name}")

    for name, spec in metrics.items():
        _walk(spec.get("expr"), metrics, tables, inputs, name)


def load_product(root: str | Path) -> tuple[dict, dict]:
    """读取并校验 product.json / formulas.json。"""
    root = Path(root)
    product = _read(root / "product.json")
    formulas = _read(root / "formulas.json")
    validate_rules(product, formulas, root)
    return product, formulas
