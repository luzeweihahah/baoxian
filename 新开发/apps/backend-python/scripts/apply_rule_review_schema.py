# -*- coding: utf-8 -*-
"""应用 rule_review 表结构（幂等）。"""
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

import pymysql

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT.parents[1] / ".env"
URL = os.environ.get("DATABASE_URL", "")
if not URL and ENV.is_file():
    for line in ENV.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("DATABASE_URL="):
            URL = line.split("=", 1)[1].strip().strip('"').strip("'")
if not URL:
    print("缺少 DATABASE_URL", file=sys.stderr)
    raise SystemExit(2)

parsed = urlparse(URL)
conn = pymysql.connect(host=parsed.hostname, port=parsed.port or 3306,
                       user=unquote(parsed.username or ""),
                       password=unquote(parsed.password or ""),
                       database=parsed.path.lstrip("/"), charset="utf8mb4",
                       autocommit=True)
sql = (ROOT / "sql" / "004_rule_review.sql").read_text(encoding="utf-8")
with conn.cursor() as cursor:
    for chunk in sql.split(";"):
        statement = "\n".join(line for line in chunk.splitlines()
                              if not line.strip().startswith("--")).strip()
        if statement:
            cursor.execute(statement)
print("rule_review 表结构已应用")
conn.close()
