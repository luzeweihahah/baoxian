import hashlib
import json
import unicodedata
from datetime import datetime, timezone

from pymysql import IntegrityError, OperationalError

from .companies import MySQLCompanyService


def clean_whitespace(value):
    return ' '.join(value.split())


def normalize_product_name(value):
    return clean_whitespace(unicodedata.normalize('NFKC', value)).lower()


class ProductIngestionService(MySQLCompanyService):
    def __init__(self, database_url, reporter=None, crawl_database_url=None):
        # The Worker still supplies crawl_database_url. Index writes use only the product database.
        super().__init__(database_url)
        self.reporter = reporter

    @staticmethod
    def _source_key(company_id, record, normalized):
        record_id = (record.get('sourceRecordId') or '').strip() or None
        if record_id:
            return 'association:' + record_id, record_id
        fallback = {
            'companyId': company_id,
            'name': normalized,
            'status': record.get('salesStatusRaw'),
            'saleDate': record.get('saleDateRaw'),
            'category': record.get('categoryCode'),
            'officialProductCode': record.get('officialProductCode'),
            'filingNumber': record.get('filingNumber'),
        }
        digest = hashlib.sha256(json.dumps(fallback, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
        return 'fallback:' + digest, None

    @staticmethod
    def _refresh_same_name_count(cursor, company_id, normalized):
        cursor.execute('SELECT COUNT(*) AS n FROM product_index_record WHERE company_id=%s AND normalized_name=%s', (company_id, normalized))
        count = cursor.fetchone()['n']
        cursor.execute('UPDATE product SET same_name_count=%s WHERE company_id=%s AND normalized_name=%s', (count, company_id, normalized))

    @staticmethod
    def _merge_detail_evidence(source, patch):
        previous = json.loads(source['detail_evidence']) if source and source['detail_evidence'] else {}
        current = {**previous, **patch}
        if 'disclosures' in patch:
            current['disclosures'] = {**previous.get('disclosures', {}), **patch['disclosures']}
        latest = patch.get('latestAttempt', {})
        if 'disclosures' in latest:
            effective = dict(current.get('disclosures', {}))
            for kind, disclosure in latest['disclosures'].items():
                if disclosure['status'] != 'unknown' or effective.get(kind, {}).get('status', 'unknown') == 'unknown':
                    effective[kind] = disclosure
            current['disclosures'] = effective
        if latest.get('company', {}).get('raw') is not None:
            current['company'] = latest['company']
        filing = latest.get('filing')
        earlier = current.get('filing', {})
        if filing and (filing['status'] != 'missing' or not earlier):
            same_verified_code = earlier.get('status') == 'verified' and earlier['normalized'] == filing['normalized']
            incomplete = (filing['status'] == 'homepage_only' or
                          (filing['status'] == 'structured_only' and filing['homepage']['status'] in ('failed', 'not_read')))
            if not (same_verified_code and incomplete):
                current['filing'] = filing
        return json.dumps(current, ensure_ascii=False)

    def has_association_record(self, termsno):
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute('SELECT 1 FROM product_index_record WHERE source_key=%s', ('association:' + termsno,))
            return cursor.fetchone() is not None

    def update_association_detail(self, termsno, patch):
        with self._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            cursor.execute('SELECT id,detail_evidence FROM product_index_record WHERE source_key=%s FOR UPDATE',
                           ('association:' + termsno,))
            source = cursor.fetchone()
            if source is None:
                raise ValueError(f'协会记录尚未索引：{termsno}')
            self._update(cursor, 'product_index_record', source['id'], {'detail_evidence': self._merge_detail_evidence(source, patch)})
            connection.commit()

    def upsert(self, record, category, task_id=None, *, detail_evidence=None):
        """Save one index record and keep its product ID for subsequent termsno writes.

        Detail evidence is a JSON object patch. Put attempt metadata in latestAttempt,
        filing evidence in filing, and per-material evidence in disclosures. Omitted
        keys and omitted disclosure types retain their stored values. On a failed
        attempt, supply latestAttempt and omit any evidence that could not be verified.
        """
        company_name = clean_whitespace(record['companyName'])
        if not company_name:
            raise ValueError('公司名称不能为空')
        name = clean_whitespace(record['productName'])
        normalized = normalize_product_name(name)
        fetched = datetime.fromisoformat(record['fetchedAt'].replace('Z', '+00:00')).astimezone(timezone.utc).replace(tzinfo=None)
        incoming = {
            'companyName': company_name, 'name': name, 'normalizedName': normalized,
            'salesStatus': record['salesStatus'], 'salesStatusRaw': record.get('salesStatusRaw'),
            'fetchedAt': record['fetchedAt'], 'sourceUrl': record['sourceUrl'], 'category': category,
        }
        for key in ('saleDateRaw', 'sourceRecordId', 'officialProductCode', 'filingNumber'):
            if key in record:
                incoming[key] = record[key]

        # Different company names can race to claim the same termsno. Retry a rolled-back
        # transaction so the unique source key resolves to the product committed by the winner.
        for attempt in range(3):
            try:
                result, existing, previous_raw = self._upsert_index(incoming, fetched, detail_evidence)
                break
            except (IntegrityError, OperationalError) as error:
                if attempt == 2 or error.args[0] not in (1062, 1213):
                    raise

        if result['status'] != 'ambiguous':
            self._report(existing, incoming, task_id)
            if previous_raw and previous_raw != incoming['salesStatusRaw'] and self.reporter is not None:
                self.reporter.record_source_value_change(task_id, result['productId'], previous_raw, incoming['salesStatusRaw'] or '')
        return result

    def _upsert_index(self, incoming, fetched, detail_evidence):
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL READ COMMITTED')
            connection.begin()
            try:
                cursor.execute('INSERT INTO company (name) VALUES (%s) ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)', (incoming['companyName'],))
                company_id = cursor.lastrowid
                normalized = incoming['normalizedName']
                category = incoming['category']
                source_key, record_id = self._source_key(company_id, {**incoming, 'categoryCode': category['code']}, normalized)
                cursor.execute('SELECT * FROM product_index_record WHERE source_key=%s FOR UPDATE', (source_key,))
                source = cursor.fetchone()
                existing = None
                if source:
                    cursor.execute('SELECT * FROM product WHERE id=%s FOR UPDATE', (source['product_id'],))
                    existing = cursor.fetchone()
                    if record_id:
                        cursor.execute(
                            'SELECT id FROM product_index_record WHERE product_id=%s AND id<>%s AND association_record_id IS NOT NULL LIMIT 1',
                            (existing['id'], source['id']),
                        )
                        if cursor.fetchone():
                            raise ValueError('产品仍关联多个协会编号，请切换至独立索引后重试')
                elif record_id:
                    # Preserve an exact product identity created before the source row existed.
                    cursor.execute(
                        'SELECT p.* FROM product p WHERE p.company_id=%s AND p.association_record_id=%s '
                        'AND NOT EXISTS (SELECT 1 FROM product_index_record r WHERE r.product_id=p.id) '
                        'ORDER BY p.id LIMIT 1 FOR UPDATE',
                        (company_id, record_id),
                    )
                    existing = cursor.fetchone()
                else:
                    cursor.execute('SELECT * FROM product WHERE company_id=%s AND normalized_name=%s ORDER BY id', (company_id, normalized))
                    candidates = cursor.fetchall()
                    if candidates:
                        fields = {
                            'id': 'id', 'name': 'name', 'sales_status': 'salesStatus',
                            'sales_status_raw': 'salesStatusRaw', 'association_record_id': 'associationRecordId',
                            'confirmed_name': 'confirmedName', 'confirmed_sales_status': 'confirmedSalesStatus',
                        }
                        connection.rollback()
                        return {
                            'status': 'ambiguous', 'incoming': {**incoming, 'companyId': company_id},
                            'candidates': [{target: row[column] for column, target in fields.items()} for row in candidates],
                        }, None, None

                prior = source or existing or {}
                previous_raw = prior.get('sales_status_raw')
                fields = {
                    'company_id': company_id, 'name': incoming['name'], 'normalized_name': normalized,
                    'sales_status': incoming['salesStatus'], 'sales_status_raw': incoming['salesStatusRaw'],
                    'status_fetched_at': fetched, 'source_url': incoming['sourceUrl'],
                    'category_code': category['code'], 'category_name': category['name'],
                    'association_record_id': record_id,
                    'official_product_code': incoming.get('officialProductCode', prior.get('official_product_code')),
                    'filing_number': incoming.get('filingNumber', prior.get('filing_number')),
                    'sale_date_raw': incoming.get('saleDateRaw', prior.get('sale_date_raw')),
                }
                if existing:
                    product_id = existing['id']
                    product_fields = {**fields, 'identity_group': 'individual'}
                    if previous_raw and previous_raw != fields['sales_status_raw']:
                        product_fields['previous_sales_status_raw'] = previous_raw
                    self._update(cursor, 'product', product_id, product_fields)
                else:
                    self._insert(cursor, 'product', fields)
                    product_id = cursor.lastrowid

                source_fields = {**fields, 'product_id': product_id}
                if detail_evidence is not None:
                    source_fields['detail_evidence'] = self._merge_detail_evidence(source, detail_evidence)
                if source:
                    self._update(cursor, 'product_index_record', source['id'], source_fields)
                else:
                    self._insert(cursor, 'product_index_record', {**source_fields, 'source_key': source_key})

                self._refresh_same_name_count(cursor, company_id, normalized)
                if existing and (existing['company_id'], existing['normalized_name']) != (company_id, normalized):
                    self._refresh_same_name_count(cursor, existing['company_id'], existing['normalized_name'])
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

        return {'status': 'updated' if existing else 'inserted', 'productId': product_id}, existing, previous_raw

    @staticmethod
    def _insert(cursor, table, fields):
        columns = ','.join(fields)
        placeholders = ','.join(['%s'] * len(fields))
        cursor.execute(f'INSERT INTO {table} ({columns}) VALUES ({placeholders})', tuple(fields.values()))

    @staticmethod
    def _update(cursor, table, row_id, fields):
        assignments = ','.join(column + '=%s' for column in fields)
        cursor.execute(f'UPDATE {table} SET {assignments},updated_at=UTC_TIMESTAMP() WHERE id=%s', (*fields.values(), row_id))

    def _report(self, existing, incoming, task_id):
        if self.reporter is None or existing is None:
            return
        for field, column, key in (('name', 'confirmed_name', 'name'), ('salesStatus', 'confirmed_sales_status', 'salesStatus')):
            confirmed = existing[column]
            collected = incoming[key]
            if confirmed and confirmed != collected:
                self.reporter.record_correction_diff(task_id, existing['id'], field, confirmed, collected)
