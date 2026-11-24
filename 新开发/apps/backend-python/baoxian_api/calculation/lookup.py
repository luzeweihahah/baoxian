"""参数表查表：CSV 载入内存，按键精确匹配，不做任何插值或猜测。"""

from __future__ import annotations

import csv
from fractions import Fraction
from pathlib import Path


class LookupMiss(KeyError):
    """键在参数表中不存在（例如超出有效保单年度）。"""


def _as_key_value(raw: str):
    raw = (raw or "").strip()
    return int(raw) if raw.lstrip("-").isdigit() else raw


class Table:
    """一张只读参数表。"""

    def __init__(self, path: str | Path, axes: list[str], value_column: str = "value"):
        self.axes = list(axes)
        self.value_column = value_column
        self.rows: dict[tuple, Fraction] = {}
        with Path(path).open(newline="", encoding="utf-8") as stream:
            reader = csv.DictReader(stream)
            missing = [a for a in [*self.axes, value_column] if a not in (reader.fieldnames or [])]
            if missing:
                raise ValueError(f"table_columns_missing:{Path(path).name}:{','.join(missing)}")
            for row in reader:
                key = tuple(_as_key_value(row[a]) for a in self.axes)
                if key in self.rows:
                    raise ValueError(f"table_duplicate_key:{Path(path).name}:{key}")
                self.rows[key] = Fraction(row[value_column])

    def __len__(self) -> int:
        return len(self.rows)

    @classmethod
    def from_mapping(cls, axes: list[str], rows: dict[tuple, Fraction],
                     value_column: str = "value") -> "Table":
        """从已有键值（例如数据库读取结果）构造，不再读文件。"""
        instance = cls.__new__(cls)
        instance.axes = list(axes)
        instance.value_column = value_column
        instance.rows = dict(rows)
        return instance

    def get(self, values: dict) -> Fraction:
        key = tuple(values[a] for a in self.axes)
        try:
            return self.rows[key]
        except KeyError:
            raise LookupMiss(f"lookup_miss:{','.join(self.axes)}:{key}") from None
