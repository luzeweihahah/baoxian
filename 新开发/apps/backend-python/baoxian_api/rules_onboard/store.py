"""产品规则接入：文档获取、审批闸门和入库。"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

from . import extract, workflow

TYPES = ("clause", "rate_table", "cash_value_table", "prospectus")


def _database_url(explicit: str | None = None) -> str:
    url = explicit or os.environ.get("DATABASE_URL") or ""
    if not url:
        raise ValueError("缺少 DATABASE_URL")
    return url


def _connect(url: str):
    import pymysql
    parsed = urlparse(url)
    return pymysql.connect(host=parsed.hostname, port=parsed.port or 3306,
                           user=unquote(parsed.username or ""),
                           password=unquote(parsed.password or ""),
                           database=parsed.path.lstrip("/"), charset="utf8mb4",
                           cursorclass=pymysql.cursors.DictCursor)


def fetch_documents(product_id: int, out_dir: str | Path, database_url: str | None = None) -> dict:
    """从产品库取四类 current 文档，下载到 out_dir/source。"""
    import pymysql
    from baoxian_api.storage import MinioStorage

    out_dir = Path(out_dir)
    source = out_dir / "source"
    source.mkdir(parents=True, exist_ok=True)
    url = _database_url(database_url)
    with _connect(url) as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT id, type, filename, storage_key, sha256, size
                FROM document WHERE product_id=%s AND link_status='current'
                  AND type IN ('clause','rate_table','cash_value_table','prospectus')
                ORDER BY FIELD(type,'clause','rate_table','cash_value_table','prospectus')
                """,
                (product_id,),
            )
            rows = cursor.fetchall()
    if len({row["type"] for row in rows}) < 4:
        raise ValueError(f"产品 {product_id} 四类资料不齐: {[r['type'] for r in rows]}")

    storage = MinioStorage(os.environ.get("MINIO_ENDPOINT", "127.0.0.1"),
                           int(os.environ.get("MINIO_PORT", "9000")),
                           os.environ.get("MINIO_USE_SSL", "false") == "true",
                           os.environ.get("MINIO_ACCESS_KEY", "baoxian"),
                           os.environ.get("MINIO_SECRET_KEY", "baoxian_minio_dev"),
                           os.environ.get("MINIO_BUCKET", "baoxian-documents"))

    import asyncio

    async def download():
        documents = {}
        for row in rows:
            obj = await storage.get(row["storage_key"])
            target = source / row["filename"]
            target.write_bytes(obj["body"])
            documents[row["type"]] = {
                "document_id": row["id"],
                "filename": row["filename"],
                "sha256": hashlib.sha256(obj["body"]).hexdigest(),
                "path": str(target),
            }
        return documents

    documents = asyncio.run(download())
    (out_dir / "documents.json").write_text(
        json.dumps(documents, ensure_ascii=False, indent=2), encoding="utf-8")
    return documents


def prefill(product_id: int, out_dir: str | Path, rule_key: str, *,
            source_dir: str | Path | None = None, profile: str = "endowment_sum_assured",
            product_name: str = "", company: str = "", database_url: str | None = None) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if source_dir:
        source = Path(source_dir)
        documents = {
            kind: {"filename": path.name, "path": str(path)}
            for kind, path in {
                "clause": next(source.glob("100_*.pdf"), None),
                "rate_table": next(source.glob("110_*.pdf"), None),
                "cash_value_table": next(source.glob("121_*.pdf"), None),
                "prospectus": next(source.glob("300_*.pdf"), None),
            }.items() if path
        }
    else:
        documents = fetch_documents(product_id, out_dir, database_url)

    def pdf(kind):
        path = Path(documents[kind]["path"])
        if not path.is_file():
            raise ValueError(f"缺少 {kind} 文件: {path}")
        return path

    rate_layout = extract.parse_pdf_layout(pdf("rate_table"),
                                            documents["rate_table"].get("document_id", 0),
                                            "premium_rate")
    cash_layout = extract.parse_pdf_layout(pdf("cash_value_table"),
                                            documents["cash_value_table"].get("document_id", 0),
                                            "cash_value")
    (out_dir / "layout_rate.json").write_text(
        json.dumps(rate_layout, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "layout_cash.json").write_text(
        json.dumps(cash_layout, ensure_ascii=False, indent=1), encoding="utf-8")

    spec = extract.prefill_spec(rate_layout, cash_layout, {
        "product_id": product_id,
        "rule_key": rule_key,
        "product_name": product_name,
        "company": company,
        "documents": documents,
    })
    spec["profile"] = profile
    (out_dir / "spec.draft.json").write_text(
        json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    return spec


def approve(draft: str | Path, reviewer: str, notes: str = "",
            database_url: str | None = None) -> dict:
    draft = Path(draft)
    if not reviewer.strip():
        raise ValueError("reviewer 不能为空")
    issues = json.loads((draft / "issues.json").read_text(encoding="utf-8"))
    blocking = [i for i in issues if i["level"] == "blocking"]
    if blocking:
        raise ValueError(f"存在阻塞项，不能批准: {blocking}")
    verification = json.loads((draft / "verification.json").read_text(encoding="utf-8"))
    if verification["summary"]["status"] != "passed":
        raise ValueError("验算未通过，不能批准")
    digest = workflow.artifact_hash(draft)
    product = json.loads((draft / "product.json").read_text(encoding="utf-8"))
    approval = {
        "product_id": product.get("product_id"),
        "rule_key": product["product_code"],
        "reviewer": reviewer,
        "notes": notes,
        "artifact_sha256": digest,
        "approved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    (draft / "approval.json").write_text(
        json.dumps(approval, ensure_ascii=False, indent=2), encoding="utf-8")
    url = database_url or os.environ.get("DATABASE_URL")
    if url:
        with _connect(url) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO rule_review
                        (product_id, rule_key, stage, decision, reviewer, notes, artifact_sha256)
                    VALUES (%s, %s, 'approved', 'approved', %s, %s, %s)
                    """,
                    (product.get("product_id"), product["product_code"],
                     reviewer, notes, digest),
                )
            conn.commit()
    return approval


def commit(draft: str | Path, product_id: int, database_url: str | None = None,
           dry_run: bool = False) -> dict:
    from baoxian_api.calculation.models import load_product
    from baoxian_api.formula_repository import PACKAGE_ROOT, FormulaRepository

    draft = Path(draft)
    approval_path = draft / "approval.json"
    if not approval_path.is_file():
        raise ValueError("缺少 approval.json，先执行 approve")
    approval = json.loads(approval_path.read_text(encoding="utf-8"))
    digest = workflow.artifact_hash(draft)
    if approval.get("artifact_sha256") != digest:
        raise ValueError("审批后文件发生变化，需重新批准")
    url = database_url or os.environ.get("DATABASE_URL")
    if url and not dry_run:
        with _connect(url) as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT id FROM rule_review
                    WHERE product_id=%s AND rule_key=%s AND artifact_sha256=%s
                      AND decision='approved'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (product_id, approval["rule_key"], digest),
                )
                if cursor.fetchone() is None:
                    raise ValueError("数据库中没有对应的审批记录，不能入库")
    issues = json.loads((draft / "issues.json").read_text(encoding="utf-8"))
    blocking = [i for i in issues if i["level"] == "blocking"]
    if blocking:
        raise ValueError(f"存在阻塞项，不能入库: {blocking}")
    verification = json.loads((draft / "verification.json").read_text(encoding="utf-8"))
    if verification["summary"]["status"] != "passed":
        raise ValueError("验算未通过，不能入库")

    product, formulas = load_product(draft)
    if verification.get("baseline") or verification.get("generated_at"):
        product["verification"] = {
            **verification["summary"],
            "baseline": verification.get("baseline"),
            "generated_at": verification.get("generated_at"),
        }
    product["status"] = "verified"
    product["product_id"] = product_id
    write_back = json.loads(json.dumps(product))
    # 入库时文件路径相对规则包根目录
    try:
        relative = draft.resolve().relative_to(PACKAGE_ROOT)
    except ValueError:
        raise ValueError(f"草稿必须位于 {PACKAGE_ROOT} 下") from None
    for spec in product["tables"].values():
        spec["file"] = (relative / spec["file"]).as_posix()

    if dry_run:
        return {"product_id": product_id, "rule_key": product["product_code"],
                "metrics": len(formulas["metrics"]), "tables": len(product["tables"]),
                "dry_run": True, "artifact_sha256": digest}

    repository = FormulaRepository(_database_url(url))
    result = repository.upsert(product_id, product, formulas,
                               store_values=True, rule_key=product["product_code"])
    (draft / "product.json").write_text(
        json.dumps(write_back, ensure_ascii=False, indent=2), encoding="utf-8")
    (draft / "commit.json").write_text(
        json.dumps({**result, "artifact_sha256": digest,
                    "committed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    return result
