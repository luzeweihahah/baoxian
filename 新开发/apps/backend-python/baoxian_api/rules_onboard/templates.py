"""产品规则接入：按 profile 生成 product.json / formulas.json 草稿。"""
from __future__ import annotations

from fractions import Fraction


def _num(value):
    return {"num": str(value)}


def _input(name):
    return {"input": name}


def _ref(name):
    return {"ref": name}


def _op(name, *args):
    return {"op": name, "args": list(args)}


def _mul(*args):
    return _op("multiply", *args)


def _add(*args):
    return _op("add", *args)


def _max(*args):
    return _op("max", *args)


def _subtract(left, right):
    return _op("subtract", left, right)


def age_ref():
    return _add(_input("entry_age"),
                _subtract(_input("policy_year"), _num(1)))


def cumulative_premium():
    return _mul(_input("annual_premium"),
                _op("min", _input("policy_year"), _input("payment_years")))


def _death_term(spec, band):
    params = spec["formula_params"]["death"]
    cum = cumulative_premium()
    cv = _ref("cash_value")
    if band.get("mode") == "max_cum_cv":
        return _max(cum, cv)
    rate = band.get("rate", params.get("otherwise", "1.2"))
    term = _mul(cum, _num(rate))
    return _max(term, cv) if params.get("max_with_cv", True) else term


def _death_expr(spec):
    params = spec["formula_params"]["death"]
    branches = []
    for band in params.get("bands", []):
        branches.append({
            "when": _op("lt", age_ref(), _num(band["lt"])),
            "then": _death_term(spec, band),
        })
    return {"op": "piecewise", "branches": branches,
            "otherwise": _death_term(spec, {"rate": params.get("otherwise", "1.2")})}


def _maturity_year(spec):
    if not spec.get("period_input", True):
        return _num(spec.get("fixed_period") or int(next(iter(spec["periods"]))))
    return {"op": "piecewise", "branches": [
        {"when": _op("lt", _input("insurance_period"), _num(31)),
         "then": _input("insurance_period")},
    ], "otherwise": _subtract(_input("insurance_period"), _input("entry_age"))}


def _maturity_expr(spec):
    params = spec["formula_params"].get("maturity") or {"type": "none"}
    kind = params.get("type", "none")
    if kind == "none":
        return _num(0)
    if kind == "base_plus_cum":
        value = _add(_ref("base_amount"), cumulative_premium())
    elif kind == "cum_times_rate":
        value = _mul(cumulative_premium(), _num(params.get("rate", "1.0")))
    elif kind == "base":
        value = _ref("base_amount")
    else:
        raise ValueError(f"未知满期类型: {kind}")
    return {"op": "piecewise", "branches": [
        {"when": _op("eq", _input("policy_year"), _maturity_year(spec)),
         "then": value},
    ], "otherwise": _num(0)}


def build_product(spec: dict, rate_rows: dict, cash_rows: dict) -> dict:
    period_input = spec.get("period_input", True)
    periods = {int(k): v for k, v in spec["periods"].items()}
    if period_input:
        rate_axes = ["insurance_period", "sex", "entry_age", "payment_years"]
        cash_axes = ["insurance_period", "sex", "payment_years", "entry_age", "policy_year"]
    else:
        rate_axes = ["sex", "entry_age", "payment_years"]
        cash_axes = ["sex", "payment_years", "entry_age", "policy_year"]
    inputs = {
        "sex": {"type": "enum", "options": ["male", "female"], "description": "被保险人性別"},
        "entry_age": {"type": "integer", "min": int(spec["entry_age"]["min"]),
                      "max": int(spec["entry_age"]["max"]), "description": "投保年龄"},
        "payment_years": {"type": "enum", "options": spec["payment_years"],
                          "description": "交费期间，1 表示一次性交付"},
        "annual_premium": {"type": "money", "min_exclusive": 0,
                           "description": "年交保险费"},
        "policy_year": {"type": "integer", "min": 1, "max": 80,
                        "description": "保单年度（年度末）"},
    }
    if period_input:
        inputs["insurance_period"] = {
            "type": "enum", "options": sorted(periods),
            "description": "保险期间；固定年限与至指定周岁由 spec 定义",
        }
        constraints_period = {"insurance_periods": {str(k): v for k, v in periods.items()}}
    else:
        fixed = spec.get("fixed_period") or int(next(iter(periods)))
        constraints_period = {"insurance_period": int(fixed)}
    constraints = {
        **constraints_period,
        "supported_payment_years": spec["payment_years"],
        "waiting_period_days": spec["formula_params"].get("waiting_period_days", 180),
        "monthly_factor": spec["formula_params"].get("monthly_factor"),
        "notes": spec.get("notes", []),
    }
    if spec.get("payment_years_by_period"):
        constraints["payment_years_by_period"] = spec["payment_years_by_period"]
    product = {
        "product_id": spec.get("product_id"),
        "product_code": spec["rule_key"],
        "product_name": spec["product_name"],
        "company": spec.get("company", ""),
        "currency": "CNY",
        "version": int(spec.get("version", 1)),
        "status": "review",
        "sources": spec.get("sources", []),
        "inputs": inputs,
        "constraints": constraints,
        "tables": {
            "premium_rate": {
                "file": "tables/premium_rate.csv",
                "value_column": "value",
                "axes": rate_axes,
                "basis_amount": int(spec["rate_basis"]["amount"]),
                "basis_kind": spec["rate_basis"]["kind"],
                "unit": "CNY",
                "rows": len(rate_rows),
                "description": "费率表",
            },
            "cash_value": {
                "file": "tables/cash_value.csv",
                "value_column": "value",
                "axes": cash_axes,
                "basis_amount": int(spec["cash_basis"]["amount"]),
                "basis_kind": spec["cash_basis"]["kind"],
                "unit": "CNY",
                "rows": len(cash_rows),
                "description": "现金价值表",
            },
        },
    }
    return product


def build_formulas(spec: dict) -> dict:
    if spec["profile"] not in ("endowment_sum_assured", "endowment_premium"):
        raise ValueError(f"未知 profile: {spec['profile']}")
    cum = cumulative_premium()
    rate_basis = spec["rate_basis"]
    cash_basis = spec["cash_basis"]
    if rate_basis["kind"] == "sum_assured":
        base = _op("divide", _mul(_input("annual_premium"), _num(rate_basis["amount"])),
                   {"lookup": "premium_rate"})
    else:
        base = _op("divide", _mul({"lookup": "premium_rate"},
                                  _input("annual_premium")), _num(rate_basis["amount"]))
    if cash_basis["kind"] == "sum_assured":
        cash = _op("divide", _mul({"lookup": "cash_value"}, _ref("base_amount")),
                   _num(cash_basis["amount"]))
    else:
        cash = _op("divide", _mul({"lookup": "cash_value"},
                                  _input("annual_premium")), _num(cash_basis["amount"]))

    metrics = {
        "base_amount": {"title": "基本保险金额", "unit": "CNY",
                         "mode": "lookup", "expr": base},
        "cash_value": {"title": "当年度末现金价值", "unit": "CNY",
                        "mode": "lookup", "expr": cash},
        "cumulative_premium": {"title": "累计保险费", "unit": "CNY",
                                "mode": "expression", "expr": cum},
        "death_benefit": {"title": "身故保险金", "unit": "CNY",
                           "mode": "expression", "expr": _death_expr(spec)},
        "maturity_benefit": {"title": "满期保险金", "unit": "CNY",
                              "mode": "expression", "expr": _maturity_expr(spec)},
        "surrender_value": {"title": "退保金", "unit": "CNY",
                             "mode": "expression", "expr": _ref("cash_value")},
    }
    survival = spec["formula_params"].get("survival")
    if survival:
        start = int(survival.get("start_year", 6))
        rates = survival.get("rate_by_period") or {}
        rate_expr = {"op": "piecewise",
                     "branches": [
                         {"when": _op("eq", _input("insurance_period"), _num(int(period))),
                          "then": _num(rate)}
                         for period, rate in rates.items()
                     ],
                     "otherwise": _num(survival.get("default_rate", "0.02"))}
        when = _op("all",
                   _op("ge", _input("policy_year"), _num(start)),
                   _op("lt", _input("policy_year"), _maturity_year(spec)))
        metrics["annual_survival_benefit"] = {
            "title": "当年生存保险金", "unit": "CNY", "mode": "expression",
            "expr": {"op": "piecewise", "branches": [
                {"when": when, "then": _mul(_input("annual_premium"), rate_expr)},
            ], "otherwise": _num(0)},
        }
    return {
        "product_code": spec["rule_key"],
        "version": int(spec.get("version", 1)),
        "dsl": "formula-dsl-v1",
        "metrics": metrics,
    }
