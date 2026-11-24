"""规则接入 CLI。

    python -m baoxian_api.rules_onboard prefill --product-id 2265 --rule-key XYXB-2025 \
        --source-dir ../../../../source/2265 --out rules/_drafts/XYXB-2025
    python -m baoxian_api.rules_onboard prepare --draft rules/_drafts/XYXB-2025
    python -m baoxian_api.rules_onboard verify  --draft rules/_drafts/XYXB-2025
    python -m baoxian_api.rules_onboard approve --draft rules/_drafts/XYXB-2025 \
        --reviewer 张三 --notes "条款口径已确认"
    python -m baoxian_api.rules_onboard commit  --draft rules/_drafts/XYXB-2025 \
        --product-id 2265 --target rules/XYXB-2025
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from . import store, workflow


def cmd_prefill(args):
    spec = store.prefill(args.product_id, args.out, args.rule_key,
                         source_dir=args.source_dir, profile=args.profile,
                         product_name=args.product_name, company=args.company,
                         database_url=args.database_url)
    print(json.dumps({"spec": str(Path(args.out) / "spec.draft.json"),
                      "profile": spec["profile"],
                      "periods": spec["periods"],
                      "payment_years": spec["payment_years"],
                      "rate_basis": spec["rate_basis"],
                      "cash_basis": spec["cash_basis"]},
                     ensure_ascii=False, indent=2))
    print("下一步：复制 spec.draft.json 为 spec.json，补齐 formula_params 和 demo_cases。")


def cmd_prepare(args):
    draft = Path(args.draft)
    spec_path = Path(args.spec) if args.spec else draft / "spec.json"
    if not spec_path.is_file():
        raise SystemExit(f"缺少 {spec_path}；先复制 spec.draft.json 并补齐参数")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    result = workflow.prepare(draft, spec)
    summary = {
        "product": result["product"]["product_code"],
        "tables": {k: v["rows"] for k, v in result["product"]["tables"].items()},
        "issues": result["issues"],
        "verification": (result["verification"] or {}).get("summary"),
        "artifact_sha256": result["artifact_sha256"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def cmd_verify(args):
    draft = Path(args.draft)
    spec = json.loads((Path(args.spec) if args.spec else draft / "spec.json")
                      .read_text(encoding="utf-8"))
    report = workflow.verify(draft, spec)
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))


def cmd_approve(args):
    result = store.approve(args.draft, args.reviewer, args.notes,
                           database_url=args.database_url)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_commit(args):
    draft = Path(args.draft)
    if args.target:
        target = Path(args.target)
        if target.resolve() == draft.resolve():
            raise SystemExit("target 不能与 draft 相同")
        shutil.copytree(draft, target, dirs_exist_ok=True)
        draft = target
    result = store.commit(draft, args.product_id, database_url=args.database_url,
                          dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="rules_onboard")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("prefill", help="从四类 PDF 生成 spec 草稿和 layout")
    p.add_argument("--product-id", type=int, required=True)
    p.add_argument("--rule-key", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--source-dir")
    p.add_argument("--profile", default="endowment_sum_assured")
    p.add_argument("--product-name", default="")
    p.add_argument("--company", default="")
    p.add_argument("--database-url")
    p.set_defaults(func=cmd_prefill)

    p = sub.add_parser("prepare", help="建表、生成公式、验算和复核报告")
    p.add_argument("--draft", required=True)
    p.add_argument("--spec")
    p.set_defaults(func=cmd_prepare)

    p = sub.add_parser("verify", help="重新验算")
    p.add_argument("--draft", required=True)
    p.add_argument("--spec")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("approve", help="人工批准（写入 rule_review）")
    p.add_argument("--draft", required=True)
    p.add_argument("--reviewer", required=True)
    p.add_argument("--notes", default="")
    p.add_argument("--database-url")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("commit", help="审批通过后写入产品库")
    p.add_argument("--draft", required=True)
    p.add_argument("--product-id", type=int, required=True)
    p.add_argument("--target", help="可选：先把草稿复制到正式 rules 目录")
    p.add_argument("--database-url")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_commit)

    args = parser.parse_args(argv)
    return args.func(args) or 0


if __name__ == "__main__":
    raise SystemExit(main())
