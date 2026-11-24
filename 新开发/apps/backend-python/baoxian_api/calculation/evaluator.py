"""受限表达式求值：白名单算子，不接受任何代码字符串。"""

from __future__ import annotations

from fractions import Fraction


class ExpressionError(ValueError):
    """表达式执行失败。"""


def evaluate(node: dict, ctx) -> Fraction | bool:
    """按公式 DSL 求值；分支条件返回 bool。"""
    if not isinstance(node, dict):
        raise ExpressionError("expression_node_invalid")

    if "input" in node:
        return ctx.input(node["input"])
    if "num" in node:
        return Fraction(node["num"])
    if "ref" in node:
        return ctx.ref(node["ref"])
    if "lookup" in node:
        return ctx.lookup(node["lookup"])

    op = node.get("op")
    if op == "piecewise":
        for branch in node.get("branches") or []:
            if evaluate(branch["when"], ctx) is True:
                return evaluate(branch["then"], ctx)
        return evaluate(node["otherwise"], ctx)

    args = [evaluate(a, ctx) for a in node.get("args") or []]

    if op in ("all", "any"):
        if op == "all":
            return all(a is True for a in args)
        return any(a is True for a in args)
    if op in ("lt", "le", "gt", "ge", "eq", "ne"):
        if len(args) != 2:
            raise ExpressionError("comparison_requires_two_arguments")
        left, right = args
        table = {
            "lt": lambda: left < right, "le": lambda: left <= right,
            "gt": lambda: left > right, "ge": lambda: left >= right,
            "eq": lambda: left == right, "ne": lambda: left != right,
        }
        return table[op]()

    if op == "add":
        return sum(args, Fraction(0))
    if op == "subtract":
        if len(args) != 2:
            raise ExpressionError("subtract_requires_two_arguments")
        return args[0] - args[1]
    if op == "multiply":
        result = Fraction(1)
        for value in args:
            result *= value
        return result
    if op == "divide":
        if len(args) != 2:
            raise ExpressionError("divide_requires_two_arguments")
        if args[1] == 0:
            raise ExpressionError("division_by_zero")
        return args[0] / args[1]
    if op == "min":
        return min(args)
    if op == "max":
        return max(args)

    raise ExpressionError(f"unsupported_operator:{op}")
