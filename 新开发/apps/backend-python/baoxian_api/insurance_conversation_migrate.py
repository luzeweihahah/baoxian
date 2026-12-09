"""Assign a stopped legacy insurance profile to an explicit tenant and owner."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

from .insurance_conversation import ConversationStore, _BINDING_SCHEMA, _OWNER
from .insurance_profiles import load_profiles


def _open(path, mode):
    return sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True)


def _has_table(db, table):
    return db.execute('SELECT 1 FROM sqlite_master WHERE name=? AND type=?', (table, 'table')).fetchone()


def _fingerprint(rows):
    digest = sha256()
    count = 0
    for row in rows:
        digest.update(repr(row).encode('utf-8') + b'\n')
        count += 1
    return {'count': count, 'sha256': digest.hexdigest()}


def _transcript(db):
    return {
        'sessions': _fingerprint(db.execute('SELECT id FROM sessions ORDER BY id')),
        'messages': _fingerprint(db.execute('SELECT * FROM messages ORDER BY id')),
    }


def _backup(source, target, inspect):
    with target.open('xb'):
        pass
    with closing(_open(target, 'rw')) as copy:
        source.backup(copy)
        if copy.execute('PRAGMA quick_check').fetchall() != [('ok',)] or inspect(source) != inspect(copy):
            raise ValueError(f'Backup verification failed for {target.name}')


def migrate_local(*, directory, tenant, runtime, owner, backup=None):
    if not all(value.strip() for value in (tenant, runtime, owner)):
        raise ValueError('Tenant, runtime and owner are required')
    directory = directory.resolve(strict=True)
    app_path = directory / 'conversations.sqlite3'
    native_path = directory / 'hermes-home' / 'state.db'
    with closing(_open(app_path, 'rw' if backup else 'ro')) as db, db:
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE' if backup else 'BEGIN')
        if _has_table(db, 'local_conversation_migration'):
            saved = db.execute('SELECT tenant, runtime, owner, report FROM local_conversation_migration').fetchone()
            if saved[:3] != (tenant, runtime, owner):
                raise ValueError('Legacy conversations were assigned to a different owner')
            return dict(json.loads(saved[3]), status='already_migrated')
        if _has_table(db, 'conversation_profile'):
            profile = db.execute('SELECT tenant_id, runtime_id FROM conversation_profile').fetchone()
            if profile is not None and profile != (tenant, runtime):
                raise ValueError('Conversation directory belongs to another tenant or runtime')
        sql = 'SELECT id FROM conversations WHERE owner=?'
        if _has_table(db, 'conversation_bindings'):
            sql += ' AND NOT EXISTS (SELECT 1 FROM conversation_bindings WHERE conversation_id=id)'
        keys = [row[0] for row in db.execute(sql + ' ORDER BY id', (_OWNER,))]
        if not keys:
            return {'status': 'no_legacy_conversations', 'native_ids': []}
        if any(db.execute('SELECT 1 FROM turns WHERE conversation_id=? AND status=? LIMIT 1',
                          (key, 'running')).fetchone() for key in keys):
            raise ValueError('Settle running legacy turns before stopping the profile for migration')
        native_ids = [ConversationStore._native_id(key) for key in keys]
        with closing(_open(native_path, 'ro')) as native:
            native.execute('BEGIN')
            if any(native.execute('SELECT 1 FROM sessions WHERE id=?', (sid,)).fetchone() is None
                   for sid in native_ids):
                raise ValueError('A legacy conversation is missing from the native profile')
            report = dict(status='dry_run', native_ids=native_ids, tenant_id=tenant, runtime_id=runtime,
                          owner=owner, transcript=_transcript(native))
            if backup is None:
                return report
            backup = backup.expanduser().resolve()
            if backup == directory or directory in backup.parents:
                raise ValueError('The backup directory must be outside the runtime directory')
            backup.mkdir(parents=True, exist_ok=False)
            with closing(_open(app_path, 'ro')) as source:
                _backup(source, backup / app_path.name, lambda conn: _fingerprint(conn.iterdump()))
            _backup(native, backup / native_path.name, _transcript)

        for statement in _BINDING_SCHEMA:
            db.execute(statement)
        db.execute('INSERT OR IGNORE INTO conversation_profile VALUES (1, ?, ?)', (tenant, runtime))
        db.executemany('INSERT INTO conversation_bindings VALUES (?, ?, ?, NULL)',
                       ((key, tenant, runtime) for key in keys))
        db.executemany('UPDATE conversations SET owner=? WHERE id=?', ((owner, key) for key in keys))
        db.executemany("""INSERT INTO tenant_initial_requests
            SELECT ?, request_id, conversation_id FROM initial_requests WHERE conversation_id=?""",
                       ((owner, key) for key in keys))
        report.update(status='migrated', backup=str(backup))
        db.execute("""CREATE TABLE local_conversation_migration (
            tenant TEXT NOT NULL, runtime TEXT NOT NULL, owner TEXT NOT NULL, report TEXT NOT NULL
        )""")
        db.execute('INSERT INTO local_conversation_migration VALUES (?, ?, ?, ?)',
                   (tenant, runtime, owner, json.dumps(report, ensure_ascii=False)))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tenant', required=True)
    parser.add_argument('--owner', required=True)
    parser.add_argument('--profiles', default=os.environ.get('INSURANCE_HERMES_PROFILES'))
    parser.add_argument('--backup-dir', type=Path, help='apply after writing and verifying both SQLite backups')
    args = parser.parse_args(argv)
    if not args.profiles:
        parser.error('specify --profiles or INSURANCE_HERMES_PROFILES')
    try:
        profile = load_profiles(args.profiles)[args.tenant]
        report = migrate_local(directory=profile.directory, tenant=args.tenant, runtime=profile.runtime_id,
                               owner=args.owner, backup=args.backup_dir)
    except (KeyError, OSError, sqlite3.Error, ValueError) as error:
        parser.exit(1, f'Migration failed: {error}\n')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
