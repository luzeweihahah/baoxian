"""产品计算器：把 rules/ 下的规则文件变成可调用的确定性计算。"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

from .evaluator import evaluate
from .lookup import Table
from .models import RulesError, load_product, validate_rules

DEFAULT_RULES_ROOT = Path(__file__).resolve().parents[2] / "rules"
_TABLE_CACHE: dict[tuple[str, tuple[str, ...], str], Table] = {}


def _table(root: Path, name: str, spec: dict) -> Table:
    key = (str(root / spec["file"]), tuple(spec["axes"]), spec.get("value_column", "value"))
    if key not in _TABLE_CACHE:
        _TABLE_CACHE[key] = Table(key[0], list(spec["axes"]), spec.get("value_column", "value"))
    return _TABLE_CACHE[key]


def file_table(base: str | Path, name: str, spec: dict) -> Table:
    """按 spec["file"] 读取 CSV 参数表，进程内按路径缓存。"""
    return _table(Path(base), name, spec)


def display(value: Fraction | None) -> str | None:
    """金额展示：整数直接输出，否则保留两位小数（四舍五入）。"""
    if value is None:
        return None
    value = Fraction(value)
    if value.denominator == 1:
        return str(value.numerator)
    scaled = value * 100
    rounded = (scaled.numerator * 2 + scaled.denominator) // (scaled.denominator * 2)
    return f"{rounded // 100}.{rounded % 100:02d}"


class _Context:
    """一次求值使用的上下文，负责输入、引用与查表。"""

    def __init__(self, calculator: "Calculator", inputs: dict, year: int):
        self.calculator = calculator
        self.inputs = inputs
        self.year = year

    def input(self, name):
        if name == "policy_year":
            return Fraction(self.year)
        return self.inputs[name]

    def ref(self, name):
        return self.calculator._compute(name, self.inputs, self.year)

    def lookup(self, name):
        values = {**self.inputs, "policy_year": self.year}
        return self.calculator.tables[name].get(values)


class Calculator:
    """单个产品的计算器。

    用法：
        calc = Calculator(Path("rules") / "RX-ZXB-2025")
        calc.compute("cash_value", inputs, year=20)
        calc.series("cash_value", inputs)
    """

    def __init__(self, root: str | Path):
        root = Path(root)
        product, formulas = load_product(root)
        self._setup(product, formulas, root)

    @classmethod
    def from_dicts(cls, product: dict, formulas: dict, base: str | Path,
                   table_provider=None) -> "Calculator":
        """从已加载的规则字典构造。

        table_provider(name, spec) -> Table 时从外部数据源取参数表（例如数据库）；
        缺省则按 spec["file"] 读取 base 目录下的 CSV。
        """
        base = Path(base)
        validate_rules(product, formulas, base)
        instance = cls.__new__(cls)
        instance._setup(product, formulas, base, table_provider)
        return instance

    def _setup(self, product: dict, formulas: dict, base: Path, table_provider=None) -> None:
        self.root = base
        self.product = product
        self.formulas = formulas
        self.metrics = formulas["metrics"]
        if table_provider is None:
            self.tables = {name: _table(self.root, name, spec)
                           for name, spec in self.product["tables"].items()}
        else:
            self.tables = {name: table_provider(name, spec)
                           for name, spec in self.product["tables"].items()}

    # ---------- 输入校验 ----------
    def _normalize(self, inputs: dict) -> dict:
        spec = self.product["inputs"]
        required = ["sex", "entry_age", "payment_years", "annual_premium"]
        if "insurance_period" in spec:
            required.append("insurance_period")
        missing = [k for k in required if inputs.get(k) in (None, "")]
        if missing:
            raise ValueError(f"missing_inputs:{','.join(missing)}")

        out = dict(inputs)
        if out["sex"] not in spec["sex"]["options"]:
            raise ValueError(f"sex_not_supported:{out['sex']}")
        if out["payment_years"] not in spec["payment_years"]["options"]:
            raise ValueError(f"payment_years_not_supported:{out['payment_years']}")

        out["entry_age"] = int(out["entry_age"])
        if not spec["entry_age"]["min"] <= out["entry_age"] <= spec["entry_age"]["max"]:
            raise ValueError(f"entry_age_out_of_range:{out['entry_age']}")
        sex_limit = (self.product["constraints"].get("entry_age_by_sex") or {}).get(out["sex"])
        if sex_limit and not int(sex_limit["min"]) <= out["entry_age"] <= int(sex_limit["max"]):
            raise ValueError(f"entry_age_out_of_range_for_sex:{out['entry_age']}")
        out["payment_years"] = int(out["payment_years"])

        if "insurance_period" in spec:
            if out["insurance_period"] not in spec["insurance_period"]["options"]:
                raise ValueError(f"insurance_period_not_supported:{out['insurance_period']}")
            out["insurance_period"] = int(out["insurance_period"])
            allowed = (self.product["constraints"].get("payment_years_by_period") or {}).get(
                str(out["insurance_period"]))
            if allowed is not None and out["payment_years"] not in allowed:
                raise ValueError(f"payment_years_not_supported_for_period:{out['payment_years']}")

        premium = Fraction(str(out["annual_premium"]))
        if premium <= 0:
            raise ValueError("annual_premium_must_be_positive")
        out["annual_premium"] = premium
        return out

    def max_policy_year(self, inputs: dict) -> int:
        """有效保单年度上限：支持固定期限、动态期间和至指定年龄。"""
        constraints = self.product["constraints"]
        period = inputs.get("insurance_period")
        periods = constraints.get("insurance_periods")
        if period is not None and isinstance(periods, dict):
            spec = periods.get(str(period))
            if isinstance(spec, dict):
                if spec.get("years") is not None:
                    return int(spec["years"])
                if spec.get("to_age") is not None:
                    return int(spec["to_age"]) - int(inputs["entry_age"])
        if constraints.get("insurance_period") is not None:
            return int(constraints["insurance_period"])
        if constraints.get("coverage_years") is not None:
            return int(constraints["coverage_years"])
        return int(constraints["coverage_end_age"]) - int(inputs["entry_age"])

    # ---------- 计算 ----------
    def _compute(self, metric: str, inputs: dict, year: int) -> Fraction:
        if metric not in self.metrics:
            raise ValueError(f"unknown_metric:{metric}")
        cache = inputs.setdefault("__cache__", {})
        key = (metric, year)
        if key in cache:
            return cache[key]
        value = evaluate(self.metrics[metric]["expr"], _Context(self, inputs, year))
        if isinstance(value, bool) or not isinstance(value, Fraction):
            raise ValueError(f"metric_not_numeric:{metric}")
        if value < 0:
            raise ValueError(f"negative_metric_value:{metric}")
        cache[key] = value
        return value

    def compute(self, metric: str, inputs: dict, year: int | None = None) -> Fraction:
        """计算某一年度的指标；year 缺省为 1。"""
        data = self._normalize(inputs)
        target = int(year or 1)
        if target < 1 or target > self.max_policy_year(data):
            raise ValueError(f"policy_year_out_of_range:{target}")
        return self._compute(metric, data, target)

    def series(self, metric: str, inputs: dict, end_year: int | None = None) -> list[tuple[int, Fraction]]:
        """逐年计算，自动截断到保险期间届满。"""
        data = self._normalize(inputs)
        last = self.max_policy_year(data)
        if end_year is not None:
            last = min(last, int(end_year))
        return [(year, self._compute(metric, data, year)) for year in range(1, last + 1)]

    def quote(self, inputs: dict, metrics: list[str] | None = None, end_year: int | None = None) -> dict:
        """一次算出多个指标的逐年结果。"""
        data = self._normalize(inputs)
        wanted = metrics or list(self.metrics)
        result = {}
        for metric in wanted:
            result[metric] = [
                {"policy_year": year, "value": display(value), "exact": str(value)}
                for year, value in self.series(metric, inputs, end_year)
            ]
        return {
            "product_code": self.product["product_code"],
            "product_name": self.product["product_name"],
            "inputs": {k: (str(v) if isinstance(v, Fraction) else v) for k, v in data.items()
                       if not k.startswith("__")},
            "metrics": result,
        }


def open_product(product_code: str, root: str | Path | None = None) -> Calculator:
    """按产品编号打开 rules/ 下的规则目录。"""
    base = Path(root or DEFAULT_RULES_ROOT)
    target = base / product_code
    if not target.is_dir():
        raise RulesError(f"product_rules_not_found:{product_code}")
    return Calculator(target)
