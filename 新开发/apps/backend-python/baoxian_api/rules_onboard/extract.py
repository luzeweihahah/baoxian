"""产品规则接入：通用表格抽取。

从 numeric layout（rate_table / cash_value_table）中识别保险期间、交费期、
性别、年龄和数值，输出规范化行与映射清单。具体产品只提供 spec，不再写专用脚本。
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path


def cell_text(cell):
    if isinstance(cell, (list, tuple)):
        return str(cell[0]).strip()
    return str(cell).strip()


def load_layout(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def parse_pdf_layout(pdf: str | Path, document_id: int, document_type: str) -> dict:
    from baoxian_api.documents import _parse_numeric_layout

    body = Path(pdf).read_bytes()
    return _parse_numeric_layout(body, document_id, document_type,
                                 hashlib.sha256(body).hexdigest())


def logical_grid(tables: list[dict], root: dict) -> list[list[str]]:
    children = defaultdict(list)
    for table in tables:
        if table.get("continuation_of"):
            children[table["continuation_of"]].append(table)

    def collect(table_id, seen):
        out = []
        for child in children.get(table_id, []):
            if child["table_id"] in seen:
                continue
            seen.add(child["table_id"])
            out.append(child)
            out.extend(collect(child["table_id"], seen))
        return out

    grid = [[cell_text(c) for c in row] for row in root["grid"]]
    for table in sorted(collect(root["table_id"], set()),
                        key=lambda t: (t["page"], t["bbox"][1])):
        grid.extend([[cell_text(c) for c in row] for row in table["grid"]])
    return grid


def period_from_text(text: str) -> int | None:
    match = re.search(r"保险期间[：:]?\s*(\d+)\s*年", text)
    if match:
        return int(match.group(1))
    match = re.search(r"保险期间[：:]?\s*至\s*(\d+)\s*周岁", text)
    return int(match.group(1)) if match else None


def pay_from_label(label: str) -> int | None:
    label = re.sub(r"\s+", "", label)
    if label in ("一次性交付", "一次性交费"):
        return 1
    match = re.match(r"(\d+)年交", label)
    return int(match.group(1)) if match else None


def detect_basis(text: str) -> dict | None:
    compact = re.sub(r"\s+", "", text)
    for amount in (10000, 1000):
        if f"每{amount}元基本保险金额" in compact:
            return {"amount": amount, "kind": "sum_assured"}
        if f"每{amount}元保险费" in compact:
            return {"amount": amount, "kind": "premium"}
    match = re.search(r"每年交(\d+)元保险费", compact)
    if match:
        return {"amount": int(match.group(1)), "kind": "premium"}
    return None


def _roots(layout: dict) -> list[dict]:
    return [t for t in layout["tables"] if not t.get("continuation_of")]


def _rate_rows(grid: list[list[str]], spec: dict):
    """返回 (标题行, 交费期表头行)，支持 spec 指定或自动识别。"""
    hints = spec.get("extract") or {}
    title_row = hints.get("rate_title_row")
    if title_row is None:
        title_row = next((i for i, row in enumerate(grid)
                          if any("保险期间" in cell_text(c) for c in row)), None)
    if title_row is None:
        return None, None
    pay_row = hints.get("rate_pay_row")
    if pay_row is None:
        pay_row = next((i for i in range(title_row + 1, len(grid))
                        if any(pay_from_label(cell_text(c)) is not None for c in grid[i])), None)
    if pay_row is None:
        return title_row, None
    return int(title_row), int(pay_row)


def extract_rate(layout: dict, spec: dict) -> tuple[dict, list[dict]]:
    """返回 {(period, sex, age, pay): value} 和表级映射清单。"""
    periods = {int(k) for k in spec["periods"]}
    rows, manifest = {}, []
    for root in _roots(layout):
        grid = logical_grid(layout["tables"], root)
        title_row, pay_row = _rate_rows(grid, spec)
        if title_row is None or pay_row is None:
            manifest.append({"period": None, "skipped": True, "reason": "header_not_found"})
            continue
        title = " ".join(cell_text(c) for c in grid[title_row][:2])
        period = period_from_text(title)
        if period not in periods:
            manifest.append({"period": period, "title": title, "skipped": True})
            continue
        labels = [cell_text(c) for c in grid[pay_row] if cell_text(c) not in ("", "-1")]
        labels = [label for label in labels if pay_from_label(label) is not None]
        if len(labels) % 2:
            raise ValueError(f"{period} 费率表列数不是偶数: {len(labels)}")
        per_sex = len(labels) // 2
        columns = []
        for index, label in enumerate(labels):
            pay = pay_from_label(label)
            if pay is None:
                continue
            columns.append((index + 1, "male" if index < per_sex else "female", pay))
        ages = []
        for row in grid[pay_row + 1:]:
            age_text = cell_text(row[0])
            if not age_text.isdigit():
                continue
            age = int(age_text)
            ages.append(age)
            for col, sex, pay in columns:
                value = cell_text(row[col]).replace(",", "")
                if value.isdigit():
                    key = (period, sex, age, pay)
                    if key in rows and rows[key] != int(value):
                        raise ValueError(f"费率重复且不一致 {key}")
                    rows[key] = int(value)
        manifest.append({"period": period, "title": title, "ages": [min(ages), max(ages)],
                         "pay_years": sorted({pay for _, _, pay in columns}),
                         "columns": len(labels)})
    return rows, manifest


def extract_cash(layout: dict, spec: dict) -> tuple[dict, list[dict]]:
    """返回 {(period, sex, pay, age, year): value} 和组合级映射清单。"""
    periods = {int(k): v for k, v in spec["periods"].items()}
    roots = _roots(layout)
    term_re = re.compile(r"保险期间[：:]\s*(\d+)年|保险期间[：:]\s*至(\d+)周岁")
    label_re = re.compile(r"(男性|女性)\s*(一次性交付|\d+年交)")
    current_period = None
    assignments = []
    for context in layout["contexts"]:
        text = context["text"].strip()
        match = term_re.search(text)
        if match:
            current_period = int(match.group(1) or match.group(2))
            continue
        label = label_re.match(text)
        if not label:
            continue
        if current_period not in periods:
            continue
        sex = "male" if label.group(1) == "男性" else "female"
        pay = pay_from_label(label.group(2))
        if pay is None:
            raise ValueError(f"无法识别交费期: {label.group(2)}")
        candidates = [t for t in roots
                      if t["page"] == context["page"] and t["bbox"][1] >= context["bbox"][3] - 1]
        if not candidates:
            candidates = [t for t in roots if t["page"] == context["page"] + 1]
        if not candidates:
            raise ValueError(f"找不到现价表: {current_period} {sex} {pay}")
        table = min(candidates, key=lambda t: (t["page"], t["bbox"][1]))
        assignments.append((current_period, sex, pay, table))

    used = defaultdict(int)
    for period, sex, pay, table in assignments:
        used[(period, sex, pay, table["table_id"])] += 1
        if used[(period, sex, pay, table["table_id"])] > 1:
            raise ValueError(f"现价表被重复映射: {period} {sex} {pay}")

    rows, manifest = {}, []
    for period, sex, pay, table in assignments:
        if period not in periods:
            continue
        definition = periods.get(period)
        if not definition:
            raise ValueError(f"现价表期间不在 spec 中: {period}")
        grid = logical_grid(layout["tables"], table)
        if not grid or not grid[0]:
            manifest.append({"period": period, "sex": sex, "pay_years": pay,
                             "skipped": True, "reason": "empty_table"})
            continue
        ages = [int(cell_text(c)) for c in grid[0][1:] if cell_text(c).isdigit()]
        years_for_age = defaultdict(set)
        cells = 0
        for row in grid[1:]:
            year_text = cell_text(row[0])
            if not year_text.isdigit():
                continue
            year = int(year_text)
            for index, age in enumerate(ages, start=1):
                value = cell_text(row[index]).replace(",", "")
                if not value.isdigit():
                    continue
                max_year = int(definition.get("years") or (int(definition["to_age"]) - age))
                if year > max_year:
                    raise ValueError(f"现价超出期间 {period} {sex} {pay} {age}/{year}")
                key = (period, sex, pay, age, year)
                if key in rows and rows[key] != int(value):
                    raise ValueError(f"现价重复且不一致 {key}")
                rows[key] = int(value)
                years_for_age[age].add(year)
                cells += 1
        for age in ages:
            max_year = int(definition.get("years") or (int(definition["to_age"]) - age))
            missing = set(range(1, max_year + 1)) - years_for_age[age]
            if missing:
                raise ValueError(f"现价缺年度 {period} {sex} {pay} {age}: {sorted(missing)[:5]}")
        manifest.append({"period": period, "sex": sex, "pay_years": pay,
                         "ages": [min(ages), max(ages)], "years": max(years_for_age[ages[0]]),
                         "cells": cells})
    return rows, manifest


def prefill_spec(rate_layout: dict, cash_layout: dict, meta: dict) -> dict:
    """从 layout 生成 spec 草稿；公式参数留给人工确认。

    期间/交费期/年龄取费率表与现价表的交集，缺现价数据的期间不会进入草稿。
    """
    rate_periods, cash_periods = set(), set()
    rate_pays, cash_pays = set(), set()
    rate_period_pays = defaultdict(set)
    cash_period_pays = defaultdict(set)
    rate_ages, cash_ages = set(), set()
    rate_basis = None
    for root in _roots(rate_layout):
        grid = logical_grid(rate_layout["tables"], root)
        title_row, pay_row = _rate_rows(grid, {})
        if title_row is None or pay_row is None:
            continue
        title = " ".join(cell_text(c) for c in grid[title_row][:2])
        period = period_from_text(title)
        if period:
            rate_periods.add(period)
        rate_basis = rate_basis or detect_basis(title)
        labels = [cell_text(c) for c in grid[pay_row] if cell_text(c) not in ("", "-1")]
        period_pays = set()
        for label in labels:
            pay = pay_from_label(label)
            if pay is not None:
                rate_pays.add(pay)
                period_pays.add(pay)
        if period:
            rate_period_pays[period].update(period_pays)
        for row in grid[pay_row + 1:]:
            if cell_text(row[0]).isdigit():
                rate_ages.add(int(cell_text(row[0])))

    cash_basis = None
    label_re = re.compile(r"(男性|女性)\s*(一次性交付|\d+年交)")
    current_period = None
    for context in cash_layout["contexts"]:
        text = context["text"]
        cash_basis = cash_basis or detect_basis(text)
        match = re.search(r"保险期间[：:]\s*(\d+)年|保险期间[：:]\s*至(\d+)周岁", text)
        if match:
            current_period = int(match.group(1) or match.group(2))
            cash_periods.add(current_period)
            continue
        label = label_re.match(text.strip())
        if label:
            pay = pay_from_label(label.group(2))
            if pay is not None:
                cash_pays.add(pay)
                if current_period is not None:
                    cash_period_pays[current_period].add(pay)
    for root in _roots(cash_layout):
        grid = logical_grid(cash_layout["tables"], root)
        if not grid or not grid[0]:
            continue
        if not any("年度/年龄" in cell_text(c) for c in grid[0]):
            continue
        for cell in grid[0][1:]:
            if cell_text(cell).isdigit():
                cash_ages.add(int(cell_text(cell)))

    rate_basis = rate_basis or cash_basis
    cash_basis = cash_basis or rate_basis
    periods = (rate_periods & cash_periods) or (rate_periods or cash_periods)
    period_pays = {}
    for period in sorted(periods):
        rate_set = rate_period_pays.get(period, set())
        cash_set = cash_period_pays.get(period, set())
        allowed = (rate_set & cash_set) or rate_set or cash_set
        if allowed:
            period_pays[str(period)] = sorted(allowed)
    pay_years = sorted({pay for values in period_pays.values() for pay in values})
    if not pay_years:
        pay_years = sorted((rate_pays & cash_pays) or (rate_pays or cash_pays))
    ages = cash_ages or rate_ages
    period_map = {}
    for period in sorted(periods):
        period_map[str(period)] = ({"years": period} if period <= 30
                                   else {"to_age": period})
    documents = meta.get("documents") or {}
    sources = [
        {"kind": "cash_value" if kind == "cash_value_table" else kind,
         "document_id": doc.get("document_id"),
         "document": doc.get("filename")}
        for kind, doc in documents.items()
    ]
    return {
        "product_id": meta.get("product_id"),
        "rule_key": meta.get("rule_key", ""),
        "product_name": meta.get("product_name", ""),
        "company": meta.get("company", ""),
        "profile": "endowment_sum_assured",
        "documents": documents,
        "sources": sources,
        "periods": period_map,
        "payment_years": pay_years,
        "payment_years_by_period": period_pays,
        "entry_age": {"min": min(ages) if ages else 0, "max": max(ages) if ages else 68},
        "rate_basis": rate_basis or {"amount": 10000, "kind": "sum_assured"},
        "cash_basis": cash_basis or {"amount": 10000, "kind": "sum_assured"},
        "formula_params": None,
        "demo_cases": [],
    }
