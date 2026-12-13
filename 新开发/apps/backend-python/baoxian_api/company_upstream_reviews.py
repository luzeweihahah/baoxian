"""Business exceptions for upstream observations, stored in the crawl review queue."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from typing import Literal

from .tasks import upstream_fingerprint


ReviewKind = Literal['identity_conflict', 'fact_conflict', 'original_integrity', 'required_evidence']
REVIEW_TYPE = 'company_upstream'
REASONS = {
    'summary_statement_mismatch': 'fact_conflict',
    'chinalife_result_identity_mismatch': 'identity_conflict',
    'unconfirmed_report_identity': 'identity_conflict',
    'unconfirmed_source_host': 'identity_conflict',
    'unconfirmed securities filing identity': 'identity_conflict',
    'unexpected_source_url': 'identity_conflict',
    'source_hash_mismatch': 'original_integrity',
    'retained_original_unavailable_or_invalid': 'original_integrity',
    'retained_original_unavailable': 'original_integrity',
    'retained original SHA-256 mismatch': 'original_integrity',
    'securities filing digest mismatch': 'original_integrity',
    'report_unreadable': 'original_integrity',
    'field_unresolved': 'required_evidence',
    'incomplete_rating_disclosure': 'required_evidence',
    'institution_notice_unresolved': 'required_evidence',
    'dividend_table_unconfirmed': 'required_evidence',
    'nfra_legal_entity_row_unconfirmed': 'required_evidence',
    'nfra_legal_entity_attachment_unconfirmed': 'required_evidence',
}


def observation_exception(row):
    if row.get('review_kind'):
        return row['review_kind'], {'reason': row.get('failure') or row['review_kind']}
    if row.get('failure') in REASONS:
        return REASONS[row['failure']], {'reason': row['failure']}
    facts = row.get('facts', {})
    for name in ('securities_filing', 'solvency_receipt'):
        report = facts.get(name, {})
        issues = report.get('issues', [])
        for kind in ('identity_conflict', 'original_integrity', 'fact_conflict', 'required_evidence'):
            if any(REASONS.get(issue.get('reason')) == kind for issue in issues):
                return kind, {'reason': kind, 'issues': issues}
        if report.get('missing_fields'):
            return 'required_evidence', {'reason': 'missing_fields', 'fields': report['missing_fields']}
    return None


def _event(action, **details):
    return dict(action=action, at=datetime.now(timezone.utc).isoformat(), **details)


class CompanyUpstreamReviews:
    def __init__(self, tasks):
        self.tasks = tasks

    def record(self, company_id, task_id, unit_key, scope, kind, evidence):
        source = {key: scope.get(key) for key in
                  ('category', 'source', 'source_scope', 'source_url', 'report_period', 'record_key', 'ownership')}
        # A later capture of the same problem keeps its own task receipt and reuses this review.
        issues = [(issue.get('reason'), issue.get('field')) for issue in evidence.get('issues', [])]
        key = upstream_fingerprint([company_id, kind, source, evidence.get('reason'), evidence.get('sha256'),
                                    issues, evidence.get('fields')])
        with self.tasks._connect() as conn, conn.cursor() as cursor:
            cursor.execute('SELECT GET_LOCK(%s,5) AS acquired', (key,))
            if cursor.fetchone()['acquired'] != 1:
                raise RuntimeError('upstream review is busy')
            cursor.execute(
                "SELECT id FROM review_item WHERE type=%s AND payload->>'$.key'=%s",
                (REVIEW_TYPE, key),
            )
            existing = cursor.fetchone()
            if existing:
                return existing['id']
            payload = dict(key=key, company_id=company_id, kind=kind, scope=source, evidence=evidence,
                           unit_key=unit_key, assignee=None, history=[])
            cursor.execute('INSERT INTO review_item(type,status,task_id,payload) VALUES (%s,%s,%s,%s)',
                           (REVIEW_TYPE, 'pending', task_id, json.dumps(payload, ensure_ascii=False)))
            return cursor.lastrowid

    def list(self, company_id):
        with self.tasks._connect() as conn, conn.cursor() as cursor:
            cursor.execute("SELECT id,task_id,status,payload FROM review_item "
                           "WHERE type=%s AND payload->>'$.company_id'=%s ORDER BY id", (REVIEW_TYPE, str(company_id)))
            rows = cursor.fetchall()
        return [dict(id=row['id'], status=row['status'], task_id=row['task_id'], **json.loads(row['payload']))
                for row in rows]

    @contextmanager
    def _edit(self, company_id, review_id):
        with self.tasks._connect() as conn, conn.cursor() as cursor:
            conn.begin()
            cursor.execute('SELECT status,payload FROM review_item WHERE id=%s AND type=%s FOR UPDATE',
                           (review_id, REVIEW_TYPE))
            row = cursor.fetchone()
            if row is None or (payload := json.loads(row['payload']))['company_id'] != company_id:
                raise ValueError('upstream review was not found for the selected company')
            yield cursor, row['status'], payload
            cursor.execute('UPDATE review_item SET payload=%s,updated_at=UTC_TIMESTAMP() WHERE id=%s',
                           (json.dumps(payload, ensure_ascii=False), review_id))
            conn.commit()

    def assign(self, company_id, review_id, assignee, operator):
        with self._edit(company_id, review_id) as (_, status, payload):
            if status != 'pending' or payload.get('replay'):
                raise ValueError('upstream review is resolved or has a replay in progress')
            if payload['assignee'] != assignee:
                payload['assignee'] = assignee
                payload['history'].append(_event('assign', assignee=assignee, operator=operator))

    def stage(self, company_id, review_id, scope, replay, operator, note):
        with self._edit(company_id, review_id) as (cursor, status, payload):
            for field in ('category', 'report_period'):
                if scope[field] != payload['scope'][field]:
                    raise ValueError('replay category and period must match the review')
            for field in ('source', 'source_scope', 'record_key'):
                if payload['scope'][field] is not None and scope[field] != payload['scope'][field]:
                    raise ValueError('replay source and record must match the review')
            if any(event.get('replay_key') == replay and event['action'] == 'publish' for event in payload['history']):
                return
            if any(event.get('replay_key') == replay and event['action'] == 'replay_failed' for event in payload['history']):
                raise ValueError('submit a new capture after correcting the failed replay')
            if status != 'pending' or payload['assignee'] != operator:
                raise ValueError('only the assigned operator can submit a correction for an open review')
            if payload.get('replay') == replay:
                return
            if previous := payload.get('replay'):
                cursor.execute("SELECT t.id,t.status FROM crawl_task t JOIN crawl_task_unit u ON t.id=u.task_id "
                               "WHERE t.type=%s AND u.unit_key=%s ORDER BY t.id DESC LIMIT 1",
                               (REVIEW_TYPE, previous))
                task = cursor.fetchone()
                if task is None or task['status'] not in ('failed', 'partial_failed', 'cancelled'):
                    raise ValueError('upstream review already has a replay in progress')
                payload['history'].append(_event('replay_failed', replay_key=previous, task_id=task['id'],
                                                 publication=None))
            payload['replay'] = replay
            payload['history'].append(_event('replay', replay_key=replay, operator=operator, note=note))

    def finish(self, company_id, review_id, replay, task_id, publication):
        with self._edit(company_id, review_id) as (cursor, _, payload):
            if payload.get('replay') != replay:
                return
            payload.pop('replay')
            payload['history'].append(_event('publish' if publication else 'replay_failed', replay_key=replay,
                                             task_id=task_id, publication=publication))
            if publication:
                cursor.execute("UPDATE review_item SET status='resolved',resolution='replay',resolved_by=%s,"
                               "resolved_at=UTC_TIMESTAMP() WHERE id=%s", (payload['assignee'], review_id))
