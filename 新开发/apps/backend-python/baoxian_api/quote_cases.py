"""Tenant-owned quote revisions and immutable calculation results."""

from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .identity import TenantPrincipal
from .illustration import Conditions
from .illustration_tools import Year, YearMetric, YEAR_METRICS


ProductId = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
Revision = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
RequestId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


class CaseInput(BaseModel):
    model_config = ConfigDict(extra='forbid')

    product_id: ProductId
    conditions: Conditions
    request_id: RequestId


class CaseUpdate(CaseInput):
    expected_revision: Revision


class CaseReference(BaseModel):
    model_config = ConfigDict(extra='forbid')

    case_id: UUID
    revision: Revision


class CaseRevision(CaseReference):
    product_id: ProductId
    conditions: Conditions


class CaseList(BaseModel):
    items: list[CaseRevision]


class PremiumCalculation(BaseModel):
    model_config = ConfigDict(extra='forbid')

    kind: Literal['premium']


class YearsCalculation(BaseModel):
    model_config = ConfigDict(extra='forbid')

    kind: Literal['years']
    years: list[Year] = Field(min_length=1, max_length=131)
    metrics: list[YearMetric] | None = Field(default=None, min_length=1, max_length=len(YEAR_METRICS))


class FullCalculation(BaseModel):
    model_config = ConfigDict(extra='forbid')

    kind: Literal['full']


Calculation = Annotated[PremiumCalculation | YearsCalculation | FullCalculation, Field(discriminator='kind')]


class CaseCalculation(CaseReference):
    calculation: Calculation


class SaveResult(CaseCalculation):
    request_id: RequestId


class DataVersion(BaseModel):
    engine_sha256: str
    snapshot_sha256: str
    rate_source: dict | None
    cash_value_source: dict | None


class SavedResult(CaseRevision):
    result_id: UUID
    calculation: Calculation
    data_version: DataVersion
    result: dict


class CaseError(Exception):
    def __init__(self, status: int, code: str, message: str, **details):
        super().__init__(message)
        self.status = status
        self.payload = dict(code=code, message=message, **details)


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _owner(principal: TenantPrincipal):
    return principal.tenant_id, principal.principal_id


@dataclass(frozen=True)
class CaseWrite:
    principal: TenantPrincipal
    operation: Literal['create', 'update', 'save']
    request_id: str
    fingerprint: bytes

    @classmethod
    def for_request(cls, principal, operation, data, *, case_id=None):
        request = data.model_dump(mode='json', exclude={'request_id'})
        if conditions := request.get('conditions'):
            # Keep request fingerprints replayable for cases created before these fields existed.
            for field in ('payment_mode', 'coverage_years', 'single_premium'):
                if conditions.get(field) is None:
                    conditions.pop(field, None)
        payload = dict(case_id=case_id, input=request)
        return cls(principal, operation, data.request_id, sha256(encode(payload).encode()).digest())

    @property
    def key(self):
        return (*_owner(self.principal), self.principal.client_id, self.operation, self.request_id)


_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS quote_case_revisions (
    tenant_id TEXT NOT NULL,
    owner_principal_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    conditions TEXT NOT NULL,
    PRIMARY KEY (tenant_id, owner_principal_id, case_id, revision)
);
CREATE TABLE IF NOT EXISTS quote_results (
    tenant_id TEXT NOT NULL,
    owner_principal_id TEXT NOT NULL,
    result_id TEXT NOT NULL,
    case_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (tenant_id, owner_principal_id, result_id),
    FOREIGN KEY (tenant_id, owner_principal_id, case_id, revision)
        REFERENCES quote_case_revisions (tenant_id, owner_principal_id, case_id, revision)
);
CREATE TABLE IF NOT EXISTS quote_requests (
    tenant_id TEXT NOT NULL,
    owner_principal_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    request_id TEXT NOT NULL,
    fingerprint BLOB NOT NULL,
    object_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    PRIMARY KEY (tenant_id, owner_principal_id, client_id, operation, request_id)
);
COMMIT;
"""


class QuoteCases:
    def __init__(self, path: Path):
        self.path = path.expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)

    def _connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys = ON')
        return db

    @staticmethod
    def _case(row):
        return dict(case_id=row['case_id'], revision=row['revision'], product_id=row['product_id'],
                    conditions=json.loads(row['conditions']))

    def _read_case(self, db, principal, case_id, revision):
        row = db.execute(
            """SELECT case_id, revision, product_id, conditions FROM quote_case_revisions
               WHERE tenant_id = ? AND owner_principal_id = ? AND case_id = ?
                 AND (? IS NULL OR revision = ?)
               ORDER BY revision DESC LIMIT 1""",
            (*_owner(principal), case_id, revision, revision),
        ).fetchone()
        if row is None:
            raise CaseError(404, 'case_not_found', '试算方案或版本不存在。')
        return self._case(row)

    def read(self, principal, case_id, revision=None):
        with closing(self._connect()) as db:
            return self._read_case(db, principal, str(case_id), revision)

    def list(self, principal, *, limit, offset):
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT current.case_id, current.revision, current.product_id, current.conditions
                   FROM quote_case_revisions AS current
                   WHERE current.tenant_id = ? AND current.owner_principal_id = ?
                     AND current.revision = (
                         SELECT MAX(revision) FROM quote_case_revisions
                         WHERE tenant_id = current.tenant_id AND owner_principal_id = current.owner_principal_id
                           AND case_id = current.case_id
                     )
                   ORDER BY current.case_id LIMIT ? OFFSET ?""",
                (*_owner(principal), limit, offset),
            )
            return [self._case(row) for row in rows]

    @staticmethod
    def _read_result(db, principal, result_id):
        row = db.execute(
            """SELECT payload FROM quote_results
               WHERE tenant_id = ? AND owner_principal_id = ? AND result_id = ?""",
            (*_owner(principal), result_id),
        ).fetchone()
        if row is None:
            raise CaseError(404, 'result_not_found', '保存的试算结果不存在。')
        saved = json.loads(row['payload'])
        saved.pop('exact_cash_values', None)
        return saved

    def read_result(self, principal, result_id):
        with closing(self._connect()) as db:
            return self._read_result(db, principal, str(result_id))

    def _replay(self, db, request):
        row = db.execute(
            """SELECT fingerprint, object_id, revision FROM quote_requests
               WHERE tenant_id = ? AND owner_principal_id = ? AND client_id = ?
                 AND operation = ? AND request_id = ?""",
            request.key,
        ).fetchone()
        if row is None:
            return None
        if row['fingerprint'] != request.fingerprint:
            raise CaseError(409, 'request_conflict', '该请求 ID 已用于不同参数。')
        if request.operation == 'save':
            return self._read_result(db, request.principal, row['object_id'])
        return self._read_case(db, request.principal, row['object_id'], row['revision'])

    def replay(self, request):
        with closing(self._connect()) as db:
            return self._replay(db, request)

    def _write(self, request, insert):
        with closing(self._connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            previous = self._replay(db, request)
            if previous is not None:
                return previous
            payload = insert(db)
            db.execute(
                """INSERT INTO quote_requests
                   (tenant_id, owner_principal_id, client_id, operation, request_id, fingerprint, object_id, revision)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (*request.key, request.fingerprint, payload.get('result_id', payload['case_id']), payload['revision']),
            )
            return payload

    def write_revision(self, request, data, *, case_id=None):
        def insert(db):
            revision = 1
            if case_id is not None:
                current = self._read_case(db, request.principal, case_id, None)
                if current['revision'] != data.expected_revision:
                    raise CaseError(409, 'revision_conflict', '试算方案已更新。', current_revision=current['revision'])
                revision = current['revision'] + 1
            payload = dict(case_id=case_id or str(uuid4()), revision=revision, product_id=data.product_id,
                           conditions=data.conditions.model_dump(mode='json'))
            db.execute(
                """INSERT INTO quote_case_revisions
                   (tenant_id, owner_principal_id, case_id, revision, product_id, conditions)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (*_owner(request.principal), payload['case_id'], revision, data.product_id,
                 encode(payload['conditions'])),
            )
            return payload

        return self._write(request, insert)

    def save_result(self, request, payload, *, exact_cash_values=None):
        def insert(db):
            saved = dict(payload, result_id=str(uuid4()))
            archive = saved if exact_cash_values is None else dict(saved, exact_cash_values=exact_cash_values)
            db.execute(
                """INSERT INTO quote_results (tenant_id, owner_principal_id, result_id, case_id, revision, payload)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (*_owner(request.principal), saved['result_id'], saved['case_id'], saved['revision'], encode(archive)),
            )
            return saved

        return self._write(request, insert)
