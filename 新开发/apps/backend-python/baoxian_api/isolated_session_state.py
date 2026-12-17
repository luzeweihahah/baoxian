"""API-owned session state, structured receipt archive, and native-run recovery for isolated pure-MCP Hermes."""

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Iterable
import uuid


_TERMINAL_NATIVE = frozenset({"completed", "failed", "cancelled", "interrupted"})


class IdempotencyConflictError(ValueError):
    """Raised when the same (session_id, request_id) is reused with a different request fingerprint."""


class TurnNotFoundError(LookupError):
    """Raised when a requested turn or session does not exist."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def _fingerprint(payload: dict[str, Any]) -> str:
    return sha256(_json(payload).encode("utf-8")).hexdigest()


class IsolatedSessionStore:
    """SQLite store owned exclusively by baoxian_api (never shared with Hermes processes)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_schema(self) -> None:
        with self._lock, closing(self._connect()) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS isolated_sessions (
                  session_id TEXT PRIMARY KEY,
                  tenant_id TEXT NOT NULL,
                  principal_id TEXT NOT NULL,
                  runtime_id TEXT NOT NULL,
                  native_session_id TEXT NOT NULL,
                  product_id INTEGER,
                  conditions_json TEXT NOT NULL DEFAULT '{}',
                  case_id TEXT,
                  case_revision INTEGER,
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_isolated_sessions_owner
                  ON isolated_sessions (tenant_id, principal_id, updated_at);

                CREATE TABLE IF NOT EXISTS isolated_turns (
                  turn_id TEXT PRIMARY KEY,
                  session_id TEXT NOT NULL REFERENCES isolated_sessions(session_id) ON DELETE CASCADE,
                  request_id TEXT NOT NULL,
                  request_fingerprint TEXT NOT NULL,
                  idempotency_key TEXT NOT NULL,
                  native_run_id TEXT,
                  status TEXT NOT NULL,
                  inherited_state_json TEXT NOT NULL,
                  candidate_state_json TEXT NOT NULL,
                  tool_effects_json TEXT NOT NULL DEFAULT '[]',
                  script_hits_json TEXT NOT NULL DEFAULT '[]',
                  crawl_tasks_json TEXT NOT NULL DEFAULT '[]',
                  receipt_json TEXT NOT NULL DEFAULT '{}',
                  answer_digest TEXT,
                  created_at TEXT NOT NULL,
                  finished_at TEXT,
                  UNIQUE (session_id, request_id)
                );
                """
            )
            db.commit()

    def create_session(
        self,
        *,
        tenant_id: str,
        principal_id: str,
        runtime_id: str,
        native_session_id: str,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        sid = session_id or f"ises_{uuid.uuid4().hex}"
        now = _now()
        with self._lock, closing(self._connect()) as db:
            db.execute(
                """
                INSERT INTO isolated_sessions (
                  session_id, tenant_id, principal_id, runtime_id, native_session_id,
                  product_id, conditions_json, case_id, case_revision, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, NULL, '{}', NULL, NULL, ?, ?)
                """,
                (sid, tenant_id, principal_id, runtime_id, native_session_id, now, now),
            )
            db.commit()
        return {
            "session_id": sid,
            "tenant_id": tenant_id,
            "principal_id": principal_id,
            "runtime_id": runtime_id,
            "native_session_id": native_session_id,
            "product_id": None,
            "conditions": {},
            "case_id": None,
            "case_revision": None,
            "created_at": now,
            "updated_at": now,
        }

    def get_session_for_principal(self, session_id: str, *, tenant_id: str, principal_id: str) -> dict[str, Any] | None:
        with self._lock, closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM isolated_sessions WHERE session_id = ? AND tenant_id = ? AND principal_id = ?",
                (session_id, tenant_id, principal_id),
            ).fetchone()
        if row is None:
            return None
        return {
            "session_id": row["session_id"],
            "tenant_id": row["tenant_id"],
            "principal_id": row["principal_id"],
            "runtime_id": row["runtime_id"],
            "native_session_id": row["native_session_id"],
            "product_id": row["product_id"],
            "conditions": json.loads(row["conditions_json"]),
            "case_id": row["case_id"],
            "case_revision": row["case_revision"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def begin_turn(
        self,
        *,
        session_id: str,
        request_id: str,
        message: str,
        product_id: int | None = None,
        case_id: str | None = None,
        case_revision: int | None = None,
        conditions: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        req_fp = _fingerprint(
            {
                "message": message,
                "product_id": product_id,
                "case_id": case_id,
                "case_revision": case_revision,
                "conditions": conditions or {},
            }
        )
        with self._lock, closing(self._connect()) as db:
            session = db.execute("SELECT * FROM isolated_sessions WHERE session_id = ?", (session_id,)).fetchone()
            if session is None:
                raise TurnNotFoundError(f"Session not found: {session_id}")

            existing = db.execute(
                "SELECT * FROM isolated_turns WHERE session_id = ? AND request_id = ?",
                (session_id, request_id),
            ).fetchone()
            if existing is not None:
                if existing["request_fingerprint"] != req_fp:
                    raise IdempotencyConflictError("Same request_id reused with different parameters")
                return self._turn_dict(existing)

            prev_product = session["product_id"]
            prev_conditions = json.loads(session["conditions_json"])
            prev_case_id = session["case_id"]
            prev_case_rev = session["case_revision"]

            eff_product = product_id if product_id is not None else prev_product
            # Switching product clears prior product conditions to prevent cross-product contamination
            if product_id is not None and prev_product is not None and product_id != prev_product:
                eff_conditions: dict[str, Any] = dict(conditions or {})
            else:
                eff_conditions = dict(prev_conditions)
                if conditions:
                    eff_conditions.update(conditions)

            eff_case_id = case_id if case_id is not None else prev_case_id
            eff_case_rev = case_revision if case_revision is not None else prev_case_rev

            inherited_state = {
                "product_id": eff_product,
                "conditions": eff_conditions,
                "case_id": eff_case_id,
                "case_revision": eff_case_rev,
            }
            turn_id = f"iturn_{uuid.uuid4().hex}"
            # Visible ASCII key safe for Hermes POST /v1/runs Idempotency-Key header
            idem_key = f"baoxian-{sha256(f'{session_id}:{request_id}'.encode('utf-8')).hexdigest()[:32]}"
            now = _now()
            db.execute(
                """
                INSERT INTO isolated_turns (
                  turn_id, session_id, request_id, request_fingerprint, idempotency_key,
                  native_run_id, status, inherited_state_json, candidate_state_json,
                  tool_effects_json, script_hits_json, crawl_tasks_json, receipt_json, created_at
                ) VALUES (?, ?, ?, ?, ?, NULL, 'running', ?, ?, '[]', '[]', '[]', '{}', ?)
                """,
                (turn_id, session_id, request_id, req_fp, idem_key, _json(inherited_state), _json(inherited_state), now),
            )
            db.commit()
            created = db.execute("SELECT * FROM isolated_turns WHERE turn_id = ?", (turn_id,)).fetchone()
            return self._turn_dict(created)

    def replay_key_for_recovery(self, turn_id: str) -> str:
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT idempotency_key FROM isolated_turns WHERE turn_id = ?", (turn_id,)).fetchone()
        if row is None:
            raise TurnNotFoundError(f"Turn not found: {turn_id}")
        return row["idempotency_key"]

    def bind_native_run(self, turn_id: str, native_run_id: str) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT * FROM isolated_turns WHERE turn_id = ?", (turn_id,)).fetchone()
            if row is None:
                raise TurnNotFoundError(f"Turn not found: {turn_id}")
            if row["native_run_id"] and row["native_run_id"] != native_run_id:
                raise ValueError("Turn is already bound to a different native run")
            db.execute("UPDATE isolated_turns SET native_run_id = ? WHERE turn_id = ?", (native_run_id, turn_id))
            db.commit()
            updated = db.execute("SELECT * FROM isolated_turns WHERE turn_id = ?", (turn_id,)).fetchone()
            return self._turn_dict(updated)

    def stable_crawl_request_key(self, turn_id: str, product_ids: Iterable[int]) -> str:
        normalized = sorted({int(pid) for pid in product_ids})
        if not normalized:
            raise ValueError("product_ids must be non-empty")
        return f"crawl-{sha256(f'{turn_id}:{_json(normalized)}'.encode('utf-8')).hexdigest()[:32]}"

    def record_tool_effect(
        self,
        turn_id: str,
        *,
        tool_name: str,
        product_id: int | None = None,
        conditions: dict[str, Any] | None = None,
        result_ref: dict[str, Any] | None = None,
        script_hits: list[dict[str, Any]] | None = None,
        crawl_task: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT * FROM isolated_turns WHERE turn_id = ?", (turn_id,)).fetchone()
            if row is None:
                raise TurnNotFoundError(f"Turn not found: {turn_id}")
            if row["status"] != "running":
                raise ValueError("Cannot record tool effect on a settled turn")
            candidate = json.loads(row["candidate_state_json"])
            effects = json.loads(row["tool_effects_json"])
            hits = json.loads(row["script_hits_json"])
            crawls = json.loads(row["crawl_tasks_json"])

            if product_id is not None:
                if candidate.get("product_id") is not None and candidate["product_id"] != product_id:
                    candidate["conditions"] = {}
                candidate["product_id"] = product_id
            if conditions:
                candidate["conditions"] = {**candidate.get("conditions", {}), **conditions}
            effects.append({"tool": tool_name, "result_ref": result_ref, "recorded_at": _now()})
            if script_hits:
                for item in script_hits:
                    entry = {"script_code": item["script_code"], "version": int(item.get("version") or 1)}
                    if entry not in hits:
                        hits.append(entry)
            if crawl_task:
                crawls.append(dict(crawl_task))

            db.execute(
                """
                UPDATE isolated_turns
                SET candidate_state_json = ?, tool_effects_json = ?, script_hits_json = ?, crawl_tasks_json = ?
                WHERE turn_id = ?
                """,
                (_json(candidate), _json(effects), _json(hits), _json(crawls), turn_id),
            )
            db.commit()
            updated = db.execute("SELECT * FROM isolated_turns WHERE turn_id = ?", (turn_id,)).fetchone()
            return self._turn_dict(updated)

    def settle_turn(
        self,
        turn_id: str,
        *,
        native_status: str,
        answer: str,
        native_run_id: str | None = None,
    ) -> dict[str, Any]:
        if native_status not in _TERMINAL_NATIVE:
            raise ValueError(f"Non-terminal native status: {native_status}")
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT * FROM isolated_turns WHERE turn_id = ?", (turn_id,)).fetchone()
            if row is None:
                raise TurnNotFoundError(f"Turn not found: {turn_id}")
            if row["status"] != "running":
                return json.loads(row["receipt_json"])
            if native_run_id and row["native_run_id"] and row["native_run_id"] != native_run_id:
                raise ValueError("Gateway status belongs to another run")

            candidate = json.loads(row["candidate_state_json"])
            effects = json.loads(row["tool_effects_json"])
            hits = json.loads(row["script_hits_json"])
            crawls = json.loads(row["crawl_tasks_json"])
            finished_at = _now()

            if native_status == "completed" and isinstance(answer, str) and answer.strip():
                status = "completed"
                answer_digest = _digest(answer)
                receipt = {
                    "turn_id": turn_id,
                    "session_id": row["session_id"],
                    "request_id": row["request_id"],
                    "status": status,
                    "gateway_status": native_status,
                    "product_id": candidate.get("product_id"),
                    "conditions": candidate.get("conditions", {}),
                    "case_id": candidate.get("case_id"),
                    "case_revision": candidate.get("case_revision"),
                    "tool_count": len(effects),
                    "tool_effects": effects,
                    "script_hits": hits,
                    "crawl_tasks": crawls,
                    "answer_digest": answer_digest,
                    "finished_at": finished_at,
                }
                db.execute(
                    """
                    UPDATE isolated_sessions
                    SET product_id = ?, conditions_json = ?, case_id = ?, case_revision = ?, updated_at = ?
                    WHERE session_id = ?
                    """,
                    (
                        receipt["product_id"],
                        _json(receipt["conditions"]),
                        receipt["case_id"],
                        receipt["case_revision"],
                        finished_at,
                        row["session_id"],
                    ),
                )
            else:
                status = "interrupted" if native_status in {"cancelled", "interrupted"} else "failed"
                answer_digest = None
                receipt = {
                    "turn_id": turn_id,
                    "session_id": row["session_id"],
                    "request_id": row["request_id"],
                    "status": status,
                    "gateway_status": native_status,
                    "tool_count": len(effects),
                    "script_hits": hits,
                    "crawl_tasks": crawls,
                    "error": {"code": f"turn_{status}", "message": "保险 Agent 未完成当前回合"},
                    "finished_at": finished_at,
                }

            db.execute(
                """
                UPDATE isolated_turns
                SET status = ?, receipt_json = ?, answer_digest = ?, finished_at = ?
                WHERE turn_id = ?
                """,
                (status, _json(receipt), answer_digest, finished_at, turn_id),
            )
            db.commit()
            return receipt

    @staticmethod
    def _turn_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "turn_id": row["turn_id"],
            "session_id": row["session_id"],
            "request_id": row["request_id"],
            "idempotency_key": row["idempotency_key"],
            "native_run_id": row["native_run_id"],
            "status": row["status"],
            "inherited_state": json.loads(row["inherited_state_json"]),
            "candidate_state": json.loads(row["candidate_state_json"]),
            "tool_effects": json.loads(row["tool_effects_json"]),
            "script_hits": json.loads(row["script_hits_json"]),
            "crawl_tasks": json.loads(row["crawl_tasks_json"]),
            "receipt": json.loads(row["receipt_json"]),
            "answer_digest": row["answer_digest"],
            "created_at": row["created_at"],
            "finished_at": row["finished_at"],
        }
