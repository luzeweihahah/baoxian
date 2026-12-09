"""产品计算规则的数据库读写。

三张表：
  product_calculation    每个产品一行：输入项、约束、验算状态
  calculation_formula        每个可计算指标一行：表达式 JSON
  calculation_parameter_table 参数表元信息（数据仍在 CSV / 对象存储）
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
from fractions import Fraction
from pathlib import Path
from urllib.parse import unquote, urlparse

import pymysql
from pymysql.cursors import DictCursor

from .calculation.lookup import Table
from .calculation.service import file_table

PACKAGE_ROOT = Path(__file__).resolve().parents[1]

# 进程内参数表缓存：(库名, product_id, table_code) -> (updated_at, Table)
_TABLE_CACHE: dict[tuple, tuple[str, Table]] = {}

# 指标与来源文档类型的对应关系，用于自动填写 source_document_id
METRIC_DOCUMENT_TYPE = {
    "cash_value": "cash_value_table",
    "surrender_value": "cash_value_table",
    "base_amount": "rate_table",
    "cumulative_premium": "clause",
    "annual_annuity": "clause",
    "maturity_benefit": "clause",
    "death_benefit": "clause",
}


class FormulaNotFound(LookupError):
    """数据库中没有该产品的计算规则。"""


def _json(value, default=None):
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    return json.loads(value)


def _axis_value(raw):
    """维度值：纯数字转 int，其余保留字符串。"""
    raw = (raw or "").strip()
    return int(raw) if raw.lstrip("-").isdigit() else raw


class FormulaRepository:
    def __init__(self, database_url: str):
        parsed = urlparse(database_url)
        self._options = dict(
            host=parsed.hostname, port=parsed.port or 3306,
            user=unquote(parsed.username or ""), password=unquote(parsed.password or ""),
            database=parsed.path.lstrip("/"), charset="utf8mb4",
            cursorclass=DictCursor, autocommit=True, init_command="SET time_zone = '+00:00'",
        )

    def _connect(self):
        return pymysql.connect(**self._options)

    # ---------- 读 ----------
    def list_products(self) -> list[dict]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.product_id, p.name, p.official_product_code, co.name AS company,
                       c.version, c.status, c.verification, c.inputs,
                       (SELECT COUNT(*) FROM calculation_formula f WHERE f.product_id = c.product_id) AS metric_count
                FROM product_calculation c
                JOIN product p ON p.id = c.product_id
                JOIN company co ON co.id = p.company_id
                ORDER BY co.name, p.name
                """
            )
            rows = cursor.fetchall()
        return [
            {
                "product_id": row["product_id"],
                "product_code": row["official_product_code"] or f"P{row['product_id']}",
                "product_name": row["name"],
                "company": row["company"],
                "version": row["version"],
                "status": row["status"],
                "metric_count": row["metric_count"],
                "inputs": _json(row["inputs"], {}),
                "verification": _json(row["verification"], {}),
            }
            for row in rows
        ]

    def find_by_code(self, code: str) -> int | None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT c.product_id FROM product_calculation c "
                "JOIN product p ON p.id = c.product_id "
                "WHERE p.official_product_code = %s ORDER BY c.product_id LIMIT 1",
                (code,),
            )
            row = cursor.fetchone()
        return row["product_id"] if row else None

    def load(self, product_id: int) -> tuple[dict, dict, Path]:
        """返回 (product, formulas, base_dir)，可直接交给 Calculator.from_dicts。"""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT c.inputs, c.constraints, c.verification, c.version, c.status,
                       p.name, p.official_product_code, COALESCE(co.name, '') AS company
                FROM product_calculation c
                JOIN product p ON p.id = c.product_id
                LEFT JOIN company co ON co.id = p.company_id
                WHERE c.product_id = %s
                """,
                (product_id,),
            )
            head = cursor.fetchone()
            if head is None:
                raise FormulaNotFound(f"product_calculation_missing:{product_id}")

            cursor.execute(
                "SELECT metric_code, title, unit, mode, expression FROM calculation_formula "
                "WHERE product_id = %s ORDER BY id",
                (product_id,),
            )
            formula_rows = cursor.fetchall()

            cursor.execute(
                "SELECT table_code, axes, value_column, basis_amount, basis_kind, unit, "
                "storage_kind, storage_key, row_count "
                "FROM calculation_parameter_table WHERE product_id = %s ORDER BY table_code",
                (product_id,),
            )
            table_rows = cursor.fetchall()

        if not formula_rows or not table_rows:
            raise FormulaNotFound(f"product_rules_incomplete:{product_id}")

        product = {
            "product_code": head["official_product_code"] or f"P{product_id}",
            "product_name": head["name"],
            "company": head["company"],
            "version": head["version"],
            "status": head["status"],
            "currency": "CNY",
            "verification": _json(head["verification"], {}),
            "inputs": _json(head["inputs"], {}),
            "constraints": _json(head["constraints"], {}),
            "tables": {
                row["table_code"]: {
                    "file": row["storage_key"],
                    "axes": _json(row["axes"], []),
                    "value_column": row["value_column"],
                    "basis_amount": row["basis_amount"],
                    "basis_kind": row["basis_kind"],
                    "unit": row["unit"],
                    "rows": row["row_count"],
                    "storage_kind": row["storage_kind"],
                }
                for row in table_rows
            },
        }
        formulas = {
            "product_code": product["product_code"],
            "metrics": {
                row["metric_code"]: {
                    "title": row["title"],
                    "unit": row["unit"],
                    "mode": row["mode"],
                    "expr": _json(row["expression"], {}),
                }
                for row in formula_rows
            },
        }
        return product, formulas, PACKAGE_ROOT

    def find_by_rule_key(self, rule_key: str) -> int | None:
        """按跨库自然键定位产品。"""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT product_id FROM product_calculation WHERE rule_key=%s",
                (rule_key,),
            )
            row = cursor.fetchone()
        return row["product_id"] if row else None

    def _documents_by_type(self, cursor, product_id: int) -> dict:
        """取该产品当前版本的四类文档，按类型建索引。"""
        cursor.execute(
            "SELECT id, type FROM document WHERE product_id=%s AND link_status='current' ORDER BY id",
            (product_id,),
        )
        documents = {}
        for row in cursor.fetchall():
            if row["type"] and row["type"] not in documents:
                documents[row["type"]] = row["id"]
        return documents

    # ---------- 写 ----------
    def upsert(self, product_id: int, product: dict, formulas: dict,
               store_values: bool = False, rule_key: str = "") -> dict:
        """把规则字典写入三张表（按 metric_code 覆盖）。

        store_values=False（默认）时只写参数表元信息，明细继续读 CSV；
        True 时额外把明细写入 calculation_parameter_value，运行时从数据库读表。
        rule_key 是跨库定位的自然键；公式会按类型关联到该产品的 PDF。
        """
        metrics = formulas["metrics"]
        storage_kind = "database" if store_values else "csv"
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO product_calculation
                    (product_id, rule_key, version, status, inputs, constraints, verification, note)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    rule_key=VALUES(rule_key), version=VALUES(version), status=VALUES(status),
                    inputs=VALUES(inputs), constraints=VALUES(constraints),
                    verification=VALUES(verification), note=VALUES(note),
                    updated_at=UTC_TIMESTAMP()
                """,
                (
                    product_id,
                    rule_key or product.get("product_code", ""),
                    product.get("version", 1),
                    product.get("status", "draft"),
                    json.dumps(product["inputs"], ensure_ascii=False),
                    json.dumps(product.get("constraints", {}), ensure_ascii=False),
                    json.dumps(product.get("verification", {}), ensure_ascii=False),
                    product.get("note"),
                ),
            )

            documents = self._documents_by_type(cursor, product_id)

            for code, spec in metrics.items():
                cursor.execute(
                    """
                    INSERT INTO calculation_formula
                        (product_id, metric_code, title, unit, mode, expression, version, status,
                         source_document_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        title=VALUES(title), unit=VALUES(unit), mode=VALUES(mode),
                        expression=VALUES(expression), version=VALUES(version),
                        status=VALUES(status), source_document_id=VALUES(source_document_id),
                        updated_at=UTC_TIMESTAMP()
                    """,
                    (
                        product_id, code, spec.get("title", code), spec.get("unit", "CNY"),
                        spec.get("mode", "expression"),
                        json.dumps(spec["expr"], ensure_ascii=False),
                        product.get("version", 1), product.get("status", "draft"),
                        documents.get(METRIC_DOCUMENT_TYPE.get(code, "clause")),
                    ),
                )

            placeholders = ",".join(["%s"] * len(metrics))
            cursor.execute(
                f"DELETE FROM calculation_formula WHERE product_id=%s AND metric_code NOT IN ({placeholders})",
                (product_id, *metrics.keys()),
            )

            for code, spec in product["tables"].items():
                cursor.execute(
                    """
                    INSERT INTO calculation_parameter_table
                        (product_id, table_code, axes, value_column, basis_amount, basis_kind,
                         unit, storage_kind, storage_key, row_count)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        axes=VALUES(axes), value_column=VALUES(value_column),
                        basis_amount=VALUES(basis_amount), basis_kind=VALUES(basis_kind),
                        unit=VALUES(unit), storage_kind=VALUES(storage_kind),
                        storage_key=VALUES(storage_key),
                        row_count=VALUES(row_count), updated_at=UTC_TIMESTAMP()
                    """,
                    (
                        product_id, code, json.dumps(spec["axes"], ensure_ascii=False),
                        spec.get("value_column", "value"), int(spec.get("basis_amount", 10000)),
                        spec.get("basis_kind", "sum_assured"), spec.get("unit", "CNY"),
                        storage_kind, spec["file"], int(spec.get("rows", 0)),
                    ),
                )

        if store_values:
            values = self._store_values(product_id, product, formulas)
        else:
            self._clear_values(product_id)
            values = 0
        return {"product_id": product_id, "metrics": len(metrics),
                "tables": len(product["tables"]), "values": values,
                "storage_kind": storage_kind}

    # ---------- 参数表明细 ----------
    def _clear_values(self, product_id: int) -> None:
        """切回 CSV 模式时清掉已入库的明细与缓存。"""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("DELETE FROM calculation_parameter_value WHERE product_id=%s", (product_id,))
        database = self._options["database"]
        for key in [k for k in _TABLE_CACHE if k[0] == database and k[1] == product_id]:
            _TABLE_CACHE.pop(key, None)

    def _store_values(self, product_id: int, product: dict, formulas: dict) -> int:
        """把参数表 CSV 逐格写入 calculation_parameter_value（先删后插，幂等）。"""
        total = 0
        for code, spec in product["tables"].items():
            path = PACKAGE_ROOT / spec["file"]
            if not path.is_file():
                continue
            axes = spec["axes"]
            column = spec.get("value_column", "value")
            records = []
            with path.open(newline="", encoding="utf-8") as stream:
                for row in csv.DictReader(stream):
                    values = {name: _axis_value(row[name]) for name in axes}
                    digest = hashlib.sha256(
                        json.dumps(values, sort_keys=True, ensure_ascii=False).encode("utf-8")
                    ).hexdigest()
                    records.append((product_id, code, digest,
                                    json.dumps(values, ensure_ascii=False), row[column]))

            connection = self._connect()
            try:
                connection.autocommit(False)
                with connection.cursor() as cursor:
                    cursor.execute(
                        "DELETE FROM calculation_parameter_value WHERE product_id=%s AND table_code=%s",
                        (product_id, code),
                    )
                    for start in range(0, len(records), 5000):
                        cursor.executemany(
                            "INSERT INTO calculation_parameter_value "
                            "(product_id, table_code, axis_hash, axes, value) VALUES (%s, %s, %s, %s, %s)",
                            records[start:start + 5000],
                        )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
            total += len(records)
        return total

    def table_provider(self, product_id: int):
        """返回 table_provider(name, spec)，优先从数据库读明细，回退到 CSV。"""
        cache: dict[str, Table] = {}

        def provide(name: str, spec: dict) -> Table:
            if spec.get("storage_kind") != "database":
                return file_table(PACKAGE_ROOT, name, spec)
            if name not in cache:
                cache[name] = self._load_values(product_id, name, spec)
            return cache[name]

        return provide

    def _load_values(self, product_id: int, code: str, spec: dict) -> Table:
        axes = spec["axes"]
        database = self._options["database"]
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT updated_at FROM calculation_parameter_table "
                "WHERE product_id=%s AND table_code=%s",
                (product_id, code),
            )
            stamp_row = cursor.fetchone()
            stamp = str(stamp_row["updated_at"]) if stamp_row else ""

            key = (database, product_id, code)
            cached = _TABLE_CACHE.get(key)
            if cached and cached[0] == stamp:
                return cached[1]

            cursor.execute(
                "SELECT axes, value FROM calculation_parameter_value "
                "WHERE product_id=%s AND table_code=%s",
                (product_id, code),
            )
            rows = cursor.fetchall()
        mapping = {}
        for row in rows:
            values = _json(row["axes"], {})
            mapping[tuple(values[name] for name in axes)] = Fraction(str(row["value"]))
        if not mapping:
            raise FormulaNotFound(f"parameter_values_missing:{product_id}:{code}")
        table = Table.from_mapping(axes, mapping, spec.get("value_column", "value"))
        _TABLE_CACHE[key] = (stamp, table)
        return table

    # ---------- 产品定位 ----------
    def find_product(self, company: str, name: str) -> int | None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "SELECT p.id FROM product p JOIN company co ON co.id = p.company_id "
                "WHERE co.name = %s AND p.name = %s ORDER BY p.id LIMIT 1",
                (company, name),
            )
            row = cursor.fetchone()
        return row["id"] if row else None

    def ensure_product(self, company: str, name: str, official_code: str | None = None) -> int:
        """本地/演示用：公司或产品不存在时创建最小记录。"""
        normalized = re.sub(r"\s+", "", name).lower()
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT id FROM company WHERE name = %s", (company,))
            row = cursor.fetchone()
            if row:
                company_id = row["id"]
            else:
                cursor.execute("INSERT INTO company (name) VALUES (%s)", (company,))
                company_id = cursor.lastrowid

            cursor.execute(
                "SELECT id FROM product WHERE company_id = %s AND name = %s ORDER BY id LIMIT 1",
                (company_id, name),
            )
            row = cursor.fetchone()
            if row:
                return row["id"]

            cursor.execute(
                """
                INSERT INTO product
                    (company_id, name, normalized_name, sales_status, status_fetched_at,
                     source_url, category_code, category_name, official_product_code)
                VALUES (%s, %s, %s, 'unknown', UTC_TIMESTAMP(), 'manual://local', 'manual', '人工录入', %s)
                """,
                (company_id, name, normalized, official_code),
            )
            return cursor.lastrowid
