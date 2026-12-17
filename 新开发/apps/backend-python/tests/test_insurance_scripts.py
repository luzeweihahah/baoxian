import json
import os
from pathlib import Path
import unittest
from urllib.parse import urlparse, urlunparse
import uuid

import pymysql

from baoxian_api.insurance_scripts import (
    InMemoryScriptService,
    MySQLScriptService,
    ScriptValidationError,
    validate_script_for_publish,
)
from baoxian_api.script_seed_cli import main as seed_cli_main


REPO_NEW = Path(__file__).resolve().parents[3]
SQL_008 = Path(__file__).resolve().parents[1] / "sql" / "008_insurance_script.sql"
DOCKER_PRODUCT_SQL = REPO_NEW / "infrastructure" / "docker" / "mysql" / "init" / "schema" / "product.sql"
SEED_PATH = REPO_NEW / "config" / "hermes-insurance" / "scripts-seed.json"


def _sample_script(**overrides):
    base = {
        "script_code": "OBJ_TEST_SAMPLE",
        "version": 1,
        "scenario": "objection_handling",
        "product_category": "dividend_annuity",
        "title": "分红波动客观解释",
        "keywords": ["分红", "实现率", "波动"],
        "summary": "客观说明保证利益与浮动分红差异",
        "response_structure": ["共情顾虑", "说明机制", "引用实测数据", "提示风险"],
        "script_template": "关于{{product_name}}的分红表现，建议结合{{report_period}}历史实现率客观评估。",
        "slots": ["product_name", "report_period"],
        "compliance_warnings": ["历史实现率不代表未来收益"],
    }
    base.update(overrides)
    return base


class ScriptValidationAndServiceTests(unittest.TestCase):
    def test_publish_validation_rejects_undeclared_slot_and_forbidden_phrases(self):
        # Valid passes
        validate_script_for_publish(_sample_script())

        # Undeclared slot rejected
        with self.assertRaises(ScriptValidationError):
            validate_script_for_publish(
                _sample_script(script_template="产品{{product_name}}每年返还{{undeclared_slot}}。")
            )

        # Forbidden promise phrase rejected
        with self.assertRaises(ScriptValidationError):
            validate_script_for_publish(
                _sample_script(script_template="这款{{product_name}}保证分红，稳赚不赔。")
            )

        # Hardcoded unreferenced return rate / amount rejected
        with self.assertRaises(ScriptValidationError):
            validate_script_for_publish(
                _sample_script(script_template="{{product_name}}每年固定收益3.5%，年领50000元。")
            )

    def test_in_memory_seed_import_idempotent_publish_archive_and_immutable_versions(self):
        svc = InMemoryScriptService()
        # Default import creates drafts only (not auto-published)
        res1 = svc.import_seed_records([_sample_script()], publish=False, actor="tester")
        self.assertEqual(res1["inserted"], 1)
        self.assertEqual(res1["published"], 0)
        self.assertEqual(svc.search("分红实现率波动")["items"], [])

        # Re-importing identical seed is idempotent
        res2 = svc.import_seed_records([_sample_script()], publish=False, actor="tester")
        self.assertEqual(res2["skipped"], 1)

        # Explicit publish increments publish_seq and makes it searchable
        pub = svc.publish_version("OBJ_TEST_SAMPLE", 1, actor="reviewer")
        self.assertEqual(pub["publishSeq"], 1)
        found = svc.search("分红实现率波动")
        self.assertEqual(len(found["items"]), 1)
        self.assertEqual(found["items"][0]["script_code"], "OBJ_TEST_SAMPLE")
        self.assertEqual(found["publishSeq"], 1)

        # Manual revision v2 does not get overwritten by re-importing seed v1
        svc.create_draft(_sample_script(version=2, title="分红波动人工修订版"), actor="editor")
        svc.publish_version("OBJ_TEST_SAMPLE", 2, actor="reviewer")
        res3 = svc.import_seed_records([_sample_script()], publish=True, actor="tester")
        self.assertEqual(res3["skipped"], 1)
        # v1 remains immutable and inspectable
        v1 = svc.get_version("OBJ_TEST_SAMPLE", 1)
        self.assertEqual(v1["title"], "分红波动客观解释")
        self.assertEqual(v1["status"], "published")
        self.assertFalse(v1["is_current_published"])

        # Archive advances publish_seq and removes from search immediately
        arch = svc.archive_script("OBJ_TEST_SAMPLE", actor="reviewer")
        self.assertEqual(arch["publishSeq"], 3)
        self.assertEqual(svc.search("分红实现率波动")["items"], [])


class MySQLScriptMigrationTests(unittest.TestCase):
    @staticmethod
    def _base_mysql_url():
        return os.environ.get("TEST_MYSQL_ADMIN_URL") or "mysql://root:root@127.0.0.1:33307/baoxian_product_test"

    def _run_sql_script(self, conn, sql_text):
        with conn.cursor() as cur:
            for stmt in [s.strip() for s in sql_text.split(";") if s.strip()]:
                if all(line.strip().startswith("--") or not line.strip() for line in stmt.splitlines()):
                    continue
                cur.execute(stmt)

    def test_isolated_mysql_upgrade_and_fresh_init_and_seed_cli(self):
        parsed = urlparse(self._base_mysql_url())
        try:
            admin = pymysql.connect(
                host=parsed.hostname,
                port=parsed.port or 3306,
                user=parsed.username or "root",
                password=parsed.password or "",
                charset="utf8mb4",
                autocommit=True,
            )
        except Exception as exc:
            self.skipTest(f"Isolated MySQL unavailable: {exc}")

        schema_upgrade = f"test_ds02_upg_{uuid.uuid4().hex[:8]}"
        schema_fresh = f"test_ds02_new_{uuid.uuid4().hex[:8]}"
        try:
            with admin.cursor() as cur:
                cur.execute(f"CREATE DATABASE `{schema_upgrade}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
                cur.execute(f"CREATE DATABASE `{schema_fresh}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")

            # 1. Fresh init using docker product.sql (must include insurance_script tables)
            fresh_url = urlunparse(parsed._replace(path=f"/{schema_fresh}"))
            with pymysql.connect(
                host=parsed.hostname, port=parsed.port or 3306,
                user=parsed.username or "root", password=parsed.password or "",
                database=schema_fresh, charset="utf8mb4", autocommit=True,
            ) as conn_fresh:
                self._run_sql_script(conn_fresh, DOCKER_PRODUCT_SQL.read_text(encoding="utf-8"))

            # 2. Incremental upgrade using 008_insurance_script.sql
            upg_url = urlunparse(parsed._replace(path=f"/{schema_upgrade}"))
            with pymysql.connect(
                host=parsed.hostname, port=parsed.port or 3306,
                user=parsed.username or "root", password=parsed.password or "",
                database=schema_upgrade, charset="utf8mb4", autocommit=True,
            ) as conn_upg:
                self._run_sql_script(conn_upg, SQL_008.read_text(encoding="utf-8"))

            # 3. Seed CLI idempotency & publish & hot-reload archive on isolated schema
            rc1 = seed_cli_main(["--database-url", upg_url, "--seed", str(SEED_PATH), "--publish"])
            self.assertEqual(rc1, 0)
            rc2 = seed_cli_main(["--database-url", upg_url, "--seed", str(SEED_PATH), "--publish"])
            self.assertEqual(rc2, 0)

            svc = MySQLScriptService(upg_url)
            res = svc.search("客户担心分红实现率波动靠谱吗", scenario="objection_handling", top_k=3)
            self.assertTrue(any(item["script_code"] == "OBJ_DIVIDEND_FLUCTUATION" for item in res["items"]))

            # Archive removes it via publish_seq hot reload
            svc.archive_script("OBJ_DIVIDEND_FLUCTUATION", actor="test")
            res_after = svc.search("客户担心分红实现率波动靠谱吗", scenario="objection_handling", top_k=3)
            self.assertFalse(any(item["script_code"] == "OBJ_DIVIDEND_FLUCTUATION" for item in res_after["items"]))

            # Fresh schema also accepts seed CLI
            rc3 = seed_cli_main(["--database-url", fresh_url, "--seed", str(SEED_PATH), "--publish"])
            self.assertEqual(rc3, 0)
        finally:
            with admin.cursor() as cur:
                cur.execute(f"DROP DATABASE IF EXISTS `{schema_upgrade}`")
                cur.execute(f"DROP DATABASE IF EXISTS `{schema_fresh}`")
            admin.close()


if __name__ == "__main__":
    unittest.main()
