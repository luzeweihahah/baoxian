"""计算能力 HTTP 接口：规则产品清单与按客户参数测算。

公式优先从数据库读取（product_calculation / calculation_formula / calculation_parameter_table）；
数据库不可用或未登记时，回退到 rules/ 目录下的规则文件。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

import pymysql
from fastapi import Path as PathParameter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .calculation import Calculator
from .calculation.models import RulesError
from .calculation.service import DEFAULT_RULES_ROOT
from .formula_repository import FormulaNotFound, FormulaRepository

DB_ERRORS = (pymysql.err.MySQLError, OSError, FormulaNotFound)


class QuoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    product_id: int | None = Field(default=None, strict=True, ge=1)
    product_code: str | None = Field(default=None, min_length=1, max_length=64)
    sex: Literal["male", "female"]
    entry_age: int = Field(strict=True, ge=0, le=120)
    payment_years: int = Field(strict=True, ge=1, le=120)
    insurance_period: int | None = Field(default=None, strict=True, ge=1, le=120)
    annual_premium: str = Field(min_length=1, max_length=40, pattern=r"^\d+(?:\.\d+)?$")
    end_year: int | None = Field(default=None, strict=True, ge=1, le=120)
    metrics: list[str] | None = Field(default=None, max_length=20)

    @model_validator(mode="after")
    def one_product_reference(self):
        if (self.product_id is None) == (self.product_code is None):
            raise ValueError("product_id 与 product_code 必须且只能提供一个")
        return self


def install(app, rules_root: str | Path | None = None, database_url: str | None = None) -> None:
    base = Path(rules_root or DEFAULT_RULES_ROOT)
    url = database_url or os.environ.get("DATABASE_URL") or ""
    repository = FormulaRepository(url) if url else None

    def rules_dir(code: str) -> Path | None:
        target = base / code
        return target if (target / "product.json").is_file() else None

    def scan_rules() -> list[dict]:
        items = []
        if not base.is_dir():
            return items
        for folder in sorted(base.iterdir()):
            manifest = folder / "product.json"
            if not manifest.is_file():
                continue
            try:
                product = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            items.append({
                "product_id": None,
                "product_code": product.get("product_code", folder.name),
                "product_name": product.get("product_name", ""),
                "company": product.get("company", ""),
                "version": product.get("version"),
                "status": product.get("status"),
                "currency": product.get("currency", "CNY"),
                "inputs": product.get("inputs", {}),
                "verification": product.get("verification", {}),
            })
        return items

    def resolve(body: QuoteInput) -> tuple[Calculator, int | None, str]:
        if body.product_id is not None:
            if repository is None:
                raise FormulaNotFound("database_not_configured")
            product, formulas, base_dir = repository.load(body.product_id)
            return (Calculator.from_dicts(product, formulas, base_dir,
                                          repository.table_provider(body.product_id)),
                    body.product_id, "database")

        folder = rules_dir(body.product_code)
        if folder is not None:
            return Calculator(folder), None, "rules"

        if repository is not None:
            product_id = repository.find_by_code(body.product_code)
            if product_id is not None:
                product, formulas, base_dir = repository.load(product_id)
                return (Calculator.from_dicts(product, formulas, base_dir,
                                              repository.table_provider(product_id)),
                        product_id, "database")

        raise FormulaNotFound(f"rules_not_found:{body.product_code}")

    @app.get("/api/calculation/products")
    def list_rule_products():
        if repository is not None:
            try:
                items = repository.list_products()
                if items:
                    return {"source": "database", "items": items}
            except DB_ERRORS:
                pass
        return {"source": "rules", "items": scan_rules()}

    @app.get("/api/calculation/products/{product_code}")
    def get_rule_product(product_code: str = PathParameter(min_length=1, max_length=64)):
        folder = rules_dir(product_code)
        if folder is not None:
            try:
                product = json.loads((folder / "product.json").read_text(encoding="utf-8"))
                formulas = json.loads((folder / "formulas.json").read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                return JSONResponse(status_code=500, content={"code": "rules_invalid", "message": str(exc)})
            return {"source": "rules", "product": product, "metrics": _metric_list(formulas)}

        if repository is not None:
            try:
                product_id = repository.find_by_code(product_code)
                if product_id is not None:
                    product, formulas, _ = repository.load(product_id)
                    return {"source": "database", "product": product, "metrics": _metric_list(formulas)}
            except DB_ERRORS:
                pass

        return JSONResponse(status_code=404, content={"code": "rules_not_found", "message": f"没有该产品的规则：{product_code}"})

    @app.post("/api/calculation/quote")
    def quote(body: QuoteInput):
        try:
            calculator, product_id, source = resolve(body)
        except FormulaNotFound as exc:
            return JSONResponse(status_code=404, content={"code": "rules_not_found", "message": str(exc)})
        except RulesError as exc:
            return JSONResponse(status_code=500, content={"code": "rules_invalid", "message": str(exc)})
        except DB_ERRORS as exc:
            return JSONResponse(status_code=503, content={"code": "calculation_store_unavailable", "message": str(exc)})

        inputs = {
            "sex": body.sex,
            "entry_age": body.entry_age,
            "payment_years": body.payment_years,
            "annual_premium": body.annual_premium,
        }
        if body.insurance_period is not None:
            inputs["insurance_period"] = body.insurance_period

        try:
            result = calculator.quote(inputs, metrics=body.metrics, end_year=body.end_year)
        except (ValueError, KeyError) as exc:
            return JSONResponse(status_code=422, content={"code": "quote_rejected", "message": str(exc).strip('"')})

        result["product_id"] = product_id
        result["source"] = source
        result["constraints"] = calculator.product.get("constraints", {})
        result["rules_version"] = calculator.product.get("version")
        result["verification"] = _verification(calculator.product, calculator.root)
        return result


def _metric_list(formulas: dict) -> list[dict]:
    return [
        {"code": code, "title": spec.get("title", code), "unit": spec.get("unit"), "mode": spec.get("mode")}
        for code, spec in (formulas.get("metrics") or {}).items()
    ]


def _verification(product: dict, base: Path) -> dict:
    summary = product.get("verification")
    if summary:
        return summary
    path = base / "verification.json"
    if not path.is_file():
        return {"status": "missing"}
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "invalid"}
    return {**report.get("summary", {}), "baseline": report.get("baseline"), "generated_at": report.get("generated_at")}
