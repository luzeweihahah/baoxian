# -*- coding: utf-8 -*-
"""把 rules/<产品>/ 下的规则文件写入数据库。

用法（在 apps/backend-python 目录下）：
    python scripts/load_product_formula.py --rules rules/RX-ZXB-2025 --ensure-product

数据库地址取 --database-url 或环境变量 DATABASE_URL。
"""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from baoxian_api.calculation.models import load_product  # noqa: E402
from baoxian_api.formula_repository import PACKAGE_ROOT, FormulaRepository  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="把产品规则文件装入数据库")
    parser.add_argument("--rules", required=True, help="规则目录，例如 rules/RX-ZXB-2025")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--product-id", type=int, default=None)
    parser.add_argument("--ensure-product", action="store_true",
                        help="产品不存在时按公司名+产品名创建最小记录（本地演示用）")
    parser.add_argument("--store-values", action="store_true",
                        help="把参数表明细也写入数据库；缺省只写元信息，明细读 CSV")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印匹配结果与写入计划，不写数据库")
    args = parser.parse_args()

    if not args.database_url:
        print("缺少 --database-url 或环境变量 DATABASE_URL", file=sys.stderr)
        return 2

    rules = Path(args.rules).resolve()
    product, formulas = load_product(rules)

    verification_file = rules / "verification.json"
    if verification_file.is_file():
        report = json.loads(verification_file.read_text(encoding="utf-8"))
        product["verification"] = {
            **report.get("summary", {}),
            "baseline": report.get("baseline"),
            "generated_at": report.get("generated_at"),
        }

    for spec in product["tables"].values():
        spec["file"] = (rules.relative_to(PACKAGE_ROOT) / spec["file"]).as_posix()

    repository = FormulaRepository(args.database_url)
    rule_key = (product.get("rule_key") or product.get("product_code")
                or f"{product['company']}::{product['product_name']}")

    product_id = args.product_id
    matched_by = "explicit-product-id" if product_id else ""
    if product_id is None:
        product_id = repository.find_by_rule_key(rule_key)
        if product_id:
            matched_by = "rule_key"
    if product_id is None:
        product_id = repository.find_product(product["company"], product["product_name"])
        if product_id:
            matched_by = "company+name"
    if product_id is None and args.ensure_product and not args.dry_run:
        product_id = repository.ensure_product(
            product["company"], product["product_name"], product["product_code"])
        matched_by = "created"

    plan = {
        "rule_key": rule_key,
        "product_id": product_id,
        "matched_by": matched_by,
        "company": product["company"],
        "product_name": product["product_name"],
        "metrics": len(formulas["metrics"]),
        "tables": len(product["tables"]),
        "store_values": args.store_values,
    }

    if product_id is None:
        plan["action"] = "would_create" if args.ensure_product else "not_found"
        print(json.dumps(plan, ensure_ascii=False), file=sys.stderr)
        return 0 if (args.dry_run and args.ensure_product) else 3

    if args.dry_run:
        plan["action"] = "would_update"
        print(json.dumps(plan, ensure_ascii=False))
        return 0

    result = repository.upsert(product_id, product, formulas,
                               store_values=args.store_values, rule_key=rule_key)
    print(json.dumps({**plan, **result, "rules": str(rules)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
