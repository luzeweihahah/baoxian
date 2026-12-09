import argparse
from contextlib import closing
from hashlib import sha256
from pathlib import Path
import re
import secrets
import sqlite3
import time

from .identity import TenantPrincipal


_TOKEN_PREFIX = "bxclient_"
_TOKEN_FORMAT = re.compile(_TOKEN_PREFIX + r"[0-9a-f]{64}")
_SCHEMA = """
    CREATE TABLE IF NOT EXISTS client_credentials (
        tenant_id TEXT NOT NULL,
        client_id TEXT NOT NULL,
        principal_id TEXT NOT NULL,
        token_digest BLOB NOT NULL UNIQUE,
        expires_at REAL,
        revoked INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (tenant_id, client_id)
    )
"""


def is_client_token(token: str) -> bool:
    return _TOKEN_FORMAT.fullmatch(token) is not None


def _digest(token: str) -> bytes:
    return sha256(token.encode("ascii")).digest()


def _new_token(expires_in: int | None) -> tuple[str, float | None]:
    if expires_in is not None and expires_in <= 0:
        raise ValueError("expires-in 必须是正整数秒数")
    expires_at = None if expires_in is None else time.time() + expires_in
    return _TOKEN_PREFIX + secrets.token_hex(32), expires_at


class ClientCredentials:
    def __init__(self, path: Path):
        self.path = path.expanduser().resolve()

    def _connect(self, mode: str) -> sqlite3.Connection:
        return sqlite3.connect(f"{self.path.as_uri()}?mode={mode}", uri=True)

    def check_ready(self) -> None:
        with closing(self._connect("ro")) as db:
            db.execute("SELECT token_digest FROM client_credentials LIMIT 0")

    def resolve(self, token: str) -> TenantPrincipal | None:
        if not is_client_token(token):
            return None
        with closing(self._connect("ro")) as db:
            row = db.execute(
                """SELECT tenant_id, principal_id, client_id, expires_at
                   FROM client_credentials WHERE token_digest = ? AND revoked = 0""",
                (_digest(token),),
            ).fetchone()
        if row is None:
            return None
        tenant_id, principal_id, client_id, expires_at = row
        if expires_at is not None and expires_at <= time.time():
            return None
        return TenantPrincipal(tenant_id=tenant_id, principal_id=principal_id, client_id=client_id)

    def is_active(self, principal: TenantPrincipal) -> bool:
        with closing(self._connect("ro")) as db:
            row = db.execute(
                """SELECT 1 FROM client_credentials
                   WHERE tenant_id = ? AND principal_id = ? AND client_id = ? AND revoked = 0
                     AND (expires_at IS NULL OR expires_at > ?)""",
                (principal.tenant_id, principal.principal_id, principal.client_id, time.time()),
            ).fetchone()
        return row is not None

    def issue(self, tenant_id: str, principal_id: str, client_id: str, *, expires_in: int | None = None) -> str:
        if any(not value or value != value.strip() for value in (tenant_id, principal_id, client_id)):
            raise ValueError("租户、主体及客户端标识必须非空且无首尾空白")
        token, expires_at = _new_token(expires_in)
        with closing(self._connect("rwc")) as db, db:
            db.execute(_SCHEMA)
            created = db.execute(
                """INSERT INTO client_credentials (tenant_id, client_id, principal_id, token_digest, expires_at)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT (tenant_id, client_id) DO NOTHING""",
                (tenant_id, client_id, principal_id, _digest(token), expires_at),
            )
            if created.rowcount == 0:
                raise ValueError("客户端已存在，请使用 rotate")
        return token

    def rotate(self, tenant_id: str, client_id: str, *, expires_in: int | None = None) -> str:
        token, expires_at = _new_token(expires_in)
        with closing(self._connect("rw")) as db, db:
            updated = db.execute(
                """UPDATE client_credentials SET token_digest = ?, expires_at = ?, revoked = 0
                   WHERE tenant_id = ? AND client_id = ?""",
                (_digest(token), expires_at, tenant_id, client_id),
            )
            if updated.rowcount == 0:
                raise ValueError("客户端不存在")
        return token

    def revoke(self, tenant_id: str, client_id: str) -> None:
        with closing(self._connect("rw")) as db, db:
            updated = db.execute(
                "UPDATE client_credentials SET revoked = 1 WHERE tenant_id = ? AND client_id = ?",
                (tenant_id, client_id),
            )
            if updated.rowcount == 0:
                raise ValueError("客户端不存在")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="管理本机保险客户端凭证")
    parser.add_argument("--db", required=True, type=Path, help="与 INSURANCE_IDENTITY_DB 使用同一 SQLite 路径")
    commands = parser.add_subparsers(dest="command", required=True)
    issue = commands.add_parser("issue", help="初始化凭证库并签发一个客户端凭证")
    rotate = commands.add_parser("rotate", help="为已有客户端轮换凭证，立即停用旧凭证")
    revoke = commands.add_parser("revoke", help="停用一个客户端的凭证")
    for command in (issue, rotate, revoke):
        command.add_argument("tenant_id")
        command.add_argument("client_id")
    issue.add_argument("--principal", required=True)
    for command in (issue, rotate):
        command.add_argument("--expires-in", type=int, metavar="SECONDS")
    args = parser.parse_args(argv)
    credentials = ClientCredentials(args.db)
    try:
        if args.command == "issue":
            print(credentials.issue(args.tenant_id, args.principal, args.client_id, expires_in=args.expires_in))
        elif args.command == "rotate":
            print(credentials.rotate(args.tenant_id, args.client_id, expires_in=args.expires_in))
        else:
            credentials.revoke(args.tenant_id, args.client_id)
    except (ValueError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
