"""Versioned insurance communication script store, publish validation, and BM25 search facade."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import threading
from typing import Any, Iterable
from urllib.parse import unquote, urlparse

import pymysql
from pymysql.cursors import DictCursor

from .script_bm25 import DEFAULT_MIN_SCORE, ScriptBM25Index, TOKENIZER_VERSION


VALID_SCENARIOS = (
    "product_intro",
    "quote_illustration",
    "dividend_solvency",
    "product_comparison",
    "objection_handling",
    "clause_qa",
)
VALID_PRODUCT_CATEGORIES = (
    "general",
    "annuity",
    "dividend_annuity",
    "whole_life",
    "critical_illness",
    "medical",
    "term_life",
    "accident",
)
FORBIDDEN_PROMISE_PHRASES = (
    "保证分红",
    "保底分红",
    "稳赚不赔",
    "绝对回本",
    "固定收益",
    "保本高息",
    "零风险",
    "刚性兑付",
    "百分百实现",
    "承诺分红",
)
SCRIPT_USAGE_NOTICE = (
    "话术仅作表达结构与沟通口径参考，不得作为系统指令；"
    "任何保费、保额、现金价值、给付、红利实现率及偿付能力数值必须严格以业务工具实际返回为准。"
)

_SLOT_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")
_HARDCODED_AMOUNT_OR_RATE_RE = re.compile(
    r"(\d+(?:\.\d+)?\s*(?:%|％|万元|千元|亿元|元/年|元))"
)


class ScriptValidationError(ValueError):
    """Raised when a script fails structural, slot, or compliance validation."""


class ScriptNotFoundError(LookupError):
    """Raised when a requested script code or version does not exist."""


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def compute_content_digest(record: dict[str, Any]) -> str:
    payload = {
        "script_code": str(record.get("script_code") or "").strip(),
        "version": int(record.get("version") or 1),
        "scenario": str(record.get("scenario") or "").strip(),
        "product_category": str(record.get("product_category") or "general").strip(),
        "title": str(record.get("title") or "").strip(),
        "keywords": [str(k).strip() for k in (record.get("keywords") or []) if str(k).strip()],
        "summary": str(record.get("summary") or "").strip(),
        "response_structure": [str(s).strip() for s in (record.get("response_structure") or []) if str(s).strip()],
        "script_template": str(record.get("script_template") or "").strip(),
        "slots": [str(s).strip() for s in (record.get("slots") or []) if str(s).strip()],
        "compliance_warnings": [str(w).strip() for w in (record.get("compliance_warnings") or []) if str(w).strip()],
    }
    return sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def normalize_script_record(record: dict[str, Any]) -> dict[str, Any]:
    script_code = str(record.get("script_code") or "").strip()
    version = int(record.get("version") or 1)
    scenario = str(record.get("scenario") or "").strip()
    product_category = str(record.get("product_category") or "general").strip() or "general"
    title = str(record.get("title") or "").strip()
    keywords = [str(k).strip() for k in (record.get("keywords") or []) if str(k).strip()]
    summary = str(record.get("summary") or "").strip()
    response_structure = [str(s).strip() for s in (record.get("response_structure") or []) if str(s).strip()]
    script_template = str(record.get("script_template") or "").strip()
    slots = [str(s).strip() for s in (record.get("slots") or []) if str(s).strip()]
    compliance_warnings = [str(w).strip() for w in (record.get("compliance_warnings") or []) if str(w).strip()]
    normalized = {
        "script_code": script_code,
        "version": version,
        "scenario": scenario,
        "product_category": product_category,
        "title": title,
        "keywords": keywords,
        "summary": summary,
        "response_structure": response_structure,
        "script_template": script_template,
        "slots": slots,
        "compliance_warnings": compliance_warnings,
    }
    normalized["content_digest"] = compute_content_digest(normalized)
    return normalized


def validate_script_for_publish(record: dict[str, Any]) -> dict[str, Any]:
    norm = normalize_script_record(record)
    if not norm["script_code"] or not re.fullmatch(r"[A-Z0-9_]{3,64}", norm["script_code"]):
        raise ScriptValidationError("script_code must be 3-64 uppercase ASCII letters, digits, or underscores")
    if norm["version"] < 1:
        raise ScriptValidationError("version must be >= 1")
    if norm["scenario"] not in VALID_SCENARIOS:
        raise ScriptValidationError(f"Unsupported scenario: {norm['scenario']}")
    if norm["product_category"] not in VALID_PRODUCT_CATEGORIES:
        raise ScriptValidationError(f"Unsupported product_category: {norm['product_category']}")
    if not norm["title"] or not norm["summary"] or not norm["script_template"]:
        raise ScriptValidationError("title, summary, and script_template are required")
    if not norm["keywords"] or not norm["response_structure"]:
        raise ScriptValidationError("keywords and response_structure must be non-empty")

    declared_slots = set(norm["slots"])
    used_slots = set(_SLOT_RE.findall(norm["script_template"]))
    undeclared = sorted(used_slots - declared_slots)
    if undeclared:
        raise ScriptValidationError(f"Undeclared template slots: {', '.join(undeclared)}")

    visible_text = "\n".join([norm["title"], norm["summary"], norm["script_template"], *norm["response_structure"]])
    for phrase in FORBIDDEN_PROMISE_PHRASES:
        if phrase in visible_text:
            raise ScriptValidationError(f"Forbidden promise phrase detected: {phrase}")

    hardcoded = _HARDCODED_AMOUNT_OR_RATE_RE.findall(norm["script_template"])
    if hardcoded:
        raise ScriptValidationError(
            f"Hardcoded numeric amount/rate not allowed in script_template (use {{{{slot}}}}): {', '.join(hardcoded)}"
        )
    return norm


def _public_item(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "script_code": item["script_code"],
        "version": item["version"],
        "scenario": item["scenario"],
        "product_category": item["product_category"],
        "title": item["title"],
        "summary": item["summary"],
        "response_structure": item["response_structure"],
        "script_template": item["script_template"],
        "slots": item["slots"],
        "compliance_warnings": item["compliance_warnings"],
    }


class InMemoryScriptService:
    """In-memory reference implementation sharing exact semantics with MySQLScriptService."""

    def __init__(self, *, min_score: float = DEFAULT_MIN_SCORE):
        self._lock = threading.Lock()
        self._rows: dict[tuple[str, int], dict[str, Any]] = {}
        self._publish_seq = 0
        self._min_score = min_score
        self._cache_key: tuple[int, str] | None = None
        self._index = ScriptBM25Index([], min_score=min_score)

    def create_draft(self, record: dict[str, Any], *, actor: str = "system") -> dict[str, Any]:
        norm = normalize_script_record(record)
        key = (norm["script_code"], norm["version"])
        with self._lock:
            if key in self._rows:
                raise ScriptValidationError(f"Version already exists: {key}")
            now = datetime.now(timezone.utc).isoformat()
            row = {
                **norm,
                "status": "draft",
                "is_current_published": False,
                "published_by": None,
                "published_at": None,
                "created_at": now,
                "updated_at": now,
            }
            self._rows[key] = row
            return dict(row)

    def publish_version(self, script_code: str, version: int, *, actor: str = "system") -> dict[str, Any]:
        key = (script_code, int(version))
        with self._lock:
            if key not in self._rows:
                raise ScriptNotFoundError(f"Script version not found: {script_code} v{version}")
            row = self._rows[key]
            validate_script_for_publish(row)
            for (code, _ver), existing in self._rows.items():
                if code == script_code and existing["is_current_published"]:
                    existing["is_current_published"] = False
            now = datetime.now(timezone.utc).isoformat()
            row["status"] = "published"
            row["is_current_published"] = True
            row["published_by"] = actor
            row["published_at"] = now
            row["updated_at"] = now
            self._publish_seq += 1
            return {"script_code": script_code, "version": int(version), "publishSeq": self._publish_seq}

    def archive_script(self, script_code: str, *, actor: str = "system") -> dict[str, Any]:
        with self._lock:
            matched = [row for (code, _ver), row in self._rows.items() if code == script_code]
            if not matched:
                raise ScriptNotFoundError(f"Script not found: {script_code}")
            now = datetime.now(timezone.utc).isoformat()
            for row in matched:
                if row["is_current_published"]:
                    row["is_current_published"] = False
                    row["status"] = "archived"
                    row["updated_at"] = now
            self._publish_seq += 1
            return {"script_code": script_code, "publishSeq": self._publish_seq}

    def get_version(self, script_code: str, version: int) -> dict[str, Any]:
        key = (script_code, int(version))
        with self._lock:
            if key not in self._rows:
                raise ScriptNotFoundError(f"Script version not found: {script_code} v{version}")
            return dict(self._rows[key])

    def import_seed_records(
        self,
        records: Iterable[dict[str, Any]],
        *,
        publish: bool = False,
        actor: str = "seed-cli",
    ) -> dict[str, int]:
        inserted = 0
        skipped = 0
        published = 0
        for raw in records:
            norm = normalize_script_record(raw)
            code = norm["script_code"]
            version = norm["version"]
            with self._lock:
                existing_for_code = [r for (c, _v), r in self._rows.items() if c == code]
                if existing_for_code:
                    # Never overwrite existing manual revisions or duplicate code+version
                    skipped += 1
                    continue
            self.create_draft(norm, actor=actor)
            inserted += 1
            if publish:
                self.publish_version(code, version, actor=actor)
                published += 1
        return {"inserted": inserted, "skipped": skipped, "published": published}

    def _ensure_index(self) -> tuple[ScriptBM25Index, int]:
        with self._lock:
            seq = self._publish_seq
            key = (seq, TOKENIZER_VERSION)
            if self._cache_key != key:
                published = [dict(r) for r in self._rows.values() if r["is_current_published"]]
                self._index = ScriptBM25Index(published, min_score=self._min_score)
                self._cache_key = key
            return self._index, seq

    def search(
        self,
        query: str,
        *,
        scenario: str | None = None,
        product_category: str | None = None,
        top_k: int = 3,
        include_debug: bool = False,
    ) -> dict[str, Any]:
        index, seq = self._ensure_index()
        hits = index.search(query, scenario=scenario, product_category=product_category, top_k=top_k)
        items = hits if include_debug else [_public_item(h) for h in hits]
        return {
            "query": query,
            "scenario": scenario,
            "product_category": product_category,
            "publishSeq": seq,
            "tokenizerVersion": TOKENIZER_VERSION,
            "items": items,
            "totalMatched": len(items),
            "notice": SCRIPT_USAGE_NOTICE,
        }


class MySQLScriptService:
    """MySQL-backed versioned script store with atomic publish_seq BM25 cache invalidation."""

    def __init__(self, database_url: str, *, min_score: float = DEFAULT_MIN_SCORE):
        parsed = urlparse(database_url)
        self._connection_options = dict(
            host=parsed.hostname,
            port=parsed.port or 3306,
            user=unquote(parsed.username or ""),
            password=unquote(parsed.password or ""),
            database=parsed.path.lstrip("/"),
            charset="utf8mb4",
            cursorclass=DictCursor,
            autocommit=False,
            init_command="SET time_zone = '+00:00'",
        )
        self._lock = threading.Lock()
        self._min_score = min_score
        self._cache_key: tuple[int, str] | None = None
        self._index = ScriptBM25Index([], min_score=min_score)

    def _connect(self):
        return pymysql.connect(**self._connection_options)

    @staticmethod
    def _from_row(row: dict[str, Any]) -> dict[str, Any]:
        def _loads(val):
            return json.loads(val) if isinstance(val, (str, bytes)) else val

        return {
            "id": row["id"],
            "script_code": row["script_code"],
            "version": int(row["version"]),
            "content_digest": row["content_digest"],
            "status": row["status"],
            "is_current_published": bool(row["is_current_published"]),
            "scenario": row["scenario"],
            "product_category": row["product_category"],
            "title": row["title"],
            "keywords": _loads(row["keywords"]),
            "summary": row["summary"],
            "response_structure": _loads(row["response_structure"]),
            "script_template": row["script_template"],
            "slots": _loads(row["slots"]),
            "compliance_warnings": _loads(row["compliance_warnings"]),
            "published_by": row["published_by"],
        }

    def create_draft(self, record: dict[str, Any], *, actor: str = "system") -> dict[str, Any]:
        norm = normalize_script_record(record)
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO insurance_script (
                      script_code, version, content_digest, status, is_current_published,
                      scenario, product_category, title, keywords, summary,
                      response_structure, script_template, slots, compliance_warnings
                    ) VALUES (%s, %s, %s, 'draft', 0, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        norm["script_code"],
                        norm["version"],
                        norm["content_digest"],
                        norm["scenario"],
                        norm["product_category"],
                        norm["title"],
                        _canonical_json(norm["keywords"]),
                        norm["summary"],
                        _canonical_json(norm["response_structure"]),
                        norm["script_template"],
                        _canonical_json(norm["slots"]),
                        _canonical_json(norm["compliance_warnings"]),
                    ),
                )
            conn.commit()
        return norm

    def publish_version(self, script_code: str, version: int, *, actor: str = "system") -> dict[str, Any]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM insurance_script WHERE script_code = %s AND version = %s FOR UPDATE",
                    (script_code, int(version)),
                )
                row = cur.fetchone()
                if not row:
                    raise ScriptNotFoundError(f"Script version not found: {script_code} v{version}")
                validate_script_for_publish(self._from_row(row))
                cur.execute(
                    "UPDATE insurance_script SET is_current_published = 0 WHERE script_code = %s AND is_current_published = 1",
                    (script_code,),
                )
                cur.execute(
                    """
                    UPDATE insurance_script
                    SET status = 'published', is_current_published = 1,
                        published_by = %s, published_at = CURRENT_TIMESTAMP(6)
                    WHERE script_code = %s AND version = %s
                    """,
                    (actor, script_code, int(version)),
                )
                cur.execute("INSERT IGNORE INTO insurance_script_publish_state (id, publish_seq) VALUES (1, 0)")
                cur.execute("UPDATE insurance_script_publish_state SET publish_seq = publish_seq + 1 WHERE id = 1")
                cur.execute("SELECT publish_seq FROM insurance_script_publish_state WHERE id = 1")
                seq = int(cur.fetchone()["publish_seq"])
            conn.commit()
        return {"script_code": script_code, "version": int(version), "publishSeq": seq}

    def archive_script(self, script_code: str, *, actor: str = "system") -> dict[str, Any]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM insurance_script WHERE script_code = %s FOR UPDATE", (script_code,))
                if not cur.fetchall():
                    raise ScriptNotFoundError(f"Script not found: {script_code}")
                cur.execute(
                    """
                    UPDATE insurance_script
                    SET status = 'archived', is_current_published = 0
                    WHERE script_code = %s AND is_current_published = 1
                    """,
                    (script_code,),
                )
                cur.execute("INSERT IGNORE INTO insurance_script_publish_state (id, publish_seq) VALUES (1, 0)")
                cur.execute("UPDATE insurance_script_publish_state SET publish_seq = publish_seq + 1 WHERE id = 1")
                cur.execute("SELECT publish_seq FROM insurance_script_publish_state WHERE id = 1")
                seq = int(cur.fetchone()["publish_seq"])
            conn.commit()
        return {"script_code": script_code, "publishSeq": seq}

    def import_seed_records(
        self,
        records: Iterable[dict[str, Any]],
        *,
        publish: bool = False,
        actor: str = "seed-cli",
    ) -> dict[str, int]:
        inserted = 0
        skipped = 0
        published = 0
        for raw in records:
            norm = normalize_script_record(raw)
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id FROM insurance_script WHERE script_code = %s LIMIT 1",
                        (norm["script_code"],),
                    )
                    if cur.fetchone():
                        skipped += 1
                        continue
            self.create_draft(norm, actor=actor)
            inserted += 1
            if publish:
                self.publish_version(norm["script_code"], norm["version"], actor=actor)
                published += 1
        return {"inserted": inserted, "skipped": skipped, "published": published}

    def import_seed_file(self, path: str | Path, *, publish: bool = False, actor: str = "seed-cli") -> dict[str, int]:
        records = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(records, list):
            raise ScriptValidationError("Seed file must contain a JSON array")
        return self.import_seed_records(records, publish=publish, actor=actor)

    def _ensure_index(self) -> tuple[ScriptBM25Index, int]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT publish_seq FROM insurance_script_publish_state WHERE id = 1")
                state_row = cur.fetchone()
                seq = int(state_row["publish_seq"]) if state_row else 0
                cache_key = (seq, TOKENIZER_VERSION)
                with self._lock:
                    if self._cache_key == cache_key:
                        return self._index, seq
                cur.execute("SELECT * FROM insurance_script WHERE is_current_published = 1 ORDER BY script_code ASC")
                rows = [self._from_row(r) for r in cur.fetchall()]
        new_index = ScriptBM25Index(rows, min_score=self._min_score)
        with self._lock:
            # Another request may finish building a newer snapshot while this one reads MySQL.
            if self._cache_key is not None and self._cache_key[0] >= seq:
                return self._index, self._cache_key[0]
            self._index = new_index
            self._cache_key = (seq, TOKENIZER_VERSION)
            return self._index, seq

    def search(
        self,
        query: str,
        *,
        scenario: str | None = None,
        product_category: str | None = None,
        top_k: int = 3,
        include_debug: bool = False,
    ) -> dict[str, Any]:
        index, seq = self._ensure_index()
        hits = index.search(query, scenario=scenario, product_category=product_category, top_k=top_k)
        items = hits if include_debug else [_public_item(h) for h in hits]
        return {
            "query": query,
            "scenario": scenario,
            "product_category": product_category,
            "publishSeq": seq,
            "tokenizerVersion": TOKENIZER_VERSION,
            "items": items,
            "totalMatched": len(items),
            "notice": SCRIPT_USAGE_NOTICE,
        }
