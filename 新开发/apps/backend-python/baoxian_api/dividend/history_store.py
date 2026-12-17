"""MySQL snapshots and the currently effective version of each AIA query option."""

import json

from ..companies import MySQLCompanyService


def _json(value):
    return json.dumps(value, ensure_ascii=False)


class MySQLDividendHistory(MySQLCompanyService):
    def publish(self, company_id, name, source, rows, association):
        association_json = _json(association)
        with self._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            try:
                # Lock this company's exact request option before allocating its next version.
                cursor.execute('''INSERT INTO dividend_disclosure (company_id, query_name) VALUES (%s, %s)
                    ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)''', (company_id, name))
                disclosure_id = cursor.lastrowid
                cursor.execute('''SELECT id, version FROM dividend_snapshot
                    WHERE disclosure_id=%s AND source_sha256=%s AND association=CAST(%s AS JSON)''',
                               (disclosure_id, source['sha256'], association_json))
                snapshot = cursor.fetchone()
                created = snapshot is None
                if created:
                    cursor.execute('''SELECT COALESCE(MAX(version), 0) + 1 AS version
                        FROM dividend_snapshot WHERE disclosure_id=%s''', (disclosure_id,))
                    version = cursor.fetchone()['version']
                    cursor.execute('''INSERT INTO dividend_snapshot
                        (disclosure_id, version, source_sha256, source, rows_json, association)
                        VALUES (%s, %s, %s, %s, %s, %s)''',
                                   (disclosure_id, version, source['sha256'], _json(source), _json(rows), association_json))
                    snapshot = {'id': cursor.lastrowid, 'version': version}
                cursor.execute('UPDATE dividend_disclosure SET current_snapshot_id=%s WHERE id=%s',
                               (snapshot['id'], disclosure_id))
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return {**snapshot, 'created': created}

    def read(self, company_id, *, name=None, product_id=None, snapshot_id=None, history=False):
        conditions, args = ['d.company_id=%s'], [company_id]
        if snapshot_id is not None:
            conditions.append('s.id=%s')
            args.append(snapshot_id)
        elif not history:
            conditions.append('s.id=d.current_snapshot_id')
        if name is not None:
            conditions.append('d.query_name=%s')
            args.append(name)
        if product_id is not None:
            conditions.append("JSON_CONTAINS(JSON_EXTRACT(s.association, '$[*].productIds[*]'), CAST(%s AS JSON))")
            args.append(str(product_id))
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute('''SELECT s.id, d.query_name, s.version, s.source, s.rows_json, s.association,
                       s.captured_at, s.id=d.current_snapshot_id AS is_current
                FROM dividend_snapshot s JOIN dividend_disclosure d ON s.disclosure_id=d.id
                WHERE ''' + ' AND '.join(conditions) + ' ORDER BY d.query_name, s.version DESC', args)
            records = cursor.fetchall()
        result = []
        for record in records:
            rows = json.loads(record['rows_json'])
            association = json.loads(record['association'])
            source = json.loads(record['source'])
            if product_id is not None:
                association = [item for item in association if product_id in item['productIds']]
                locators = {item['locator'] for item in association}
                rows = [row for row in rows if row['locator'].partition('/yearAccountList/')[0] in locators]
            result.append({'id': record['id'], 'companyId': company_id, 'productName': record['query_name'] or None,
                           'version': record['version'], 'current': bool(record['is_current']),
                           'source': source, 'rows': rows, 'association': association,
                           'capturedAt': source.get('fetchedAt') or record['captured_at'].isoformat(timespec='microseconds') + 'Z'})
        return result
