import json
from collections import defaultdict
from datetime import datetime, timezone

from .association_detail import normalize_filing_number
from .companies import MySQLCompanyService
from .company_adapter import normalize_text
from .database_helpers import qualified_database


FIELDS = {
    'id': 'id', 'company_id': 'companyId', 'company_name': 'companyName',
    'name': 'name', 'sales_status': 'salesStatus', 'sales_status_raw': 'salesStatusRaw',
    'identity_group': 'identityGroup', 'same_name_count': 'sameNameCount',
    'sale_date_raw': 'saleDateRaw', 'previous_sales_status_raw': 'previousSalesStatusRaw',
    'status_fetched_at': 'statusFetchedAt', 'source_url': 'sourceUrl',
    'official_product_url': 'officialProductUrl', 'category_code': 'categoryCode',
    'category_name': 'categoryName', 'official_product_code': 'officialProductCode',
    'filing_number': 'filingNumber', 'confirmed_name': 'confirmedName',
    'confirmed_sales_status': 'confirmedSalesStatus', 'correction_note': 'correctionNote',
    'confirmed_at': 'confirmedAt', 'confirmed_by': 'confirmedBy',
    'effective_integration_status': 'integrationStatus',
    'integration_status_reason': 'integrationStatusReason',
    'integration_last_task_id': 'integrationLastTaskId',
    'integration_status_updated_at': 'integrationStatusUpdatedAt',
}

MATERIAL_LABELS = {
    'clause': '条款', 'rate_table': '费率表', 'cash_value_table': '现金价值表', 'prospectus': '说明书',
}


def _material_detail(kind, label, current_types, statuses, association_records):
    records = []
    for record in association_records:
        evidence = record['detailEvidence'] or {}
        disclosure = evidence.get('disclosures', {}).get(kind, {})
        records.append({
            'associationRecordId': record['associationRecordId'],
            'status': disclosure.get('status', 'unknown'),
            'reason': disclosure.get('reason') or (
                evidence.get('latestAttempt', {}).get('reason') if not disclosure else None
            ),
        })
    states = {record['status'] for record in records}
    disclosure_status = next(iter(states)) if len(states) == 1 else 'unknown'

    check = statuses.get(kind, {})
    status = check.get('status')
    reason, task_id = check.get('reason'), check.get('task_id')
    if status == 'downloaded':
        result = status
        if disclosure_status == 'not_disclosed' and not reason:
            reason = '协会详情未披露，官网已获取原件'
    elif status == 'not_found':
        result, reason = {
            'disclosed': ('disclosed_not_found', '已查完官网范围，未见对应附件'),
            'not_disclosed': ('not_provided', '协会详情明确无附件，官网查全未见'),
            'unknown': ('not_found', '官网查全未见，协会披露情况未知'),
        }[disclosure_status]
    elif status in ('search_failed', 'download_failed', 'attribution_pending'):
        result = status
        reason = reason or {
            'search_failed': '官网目录未能查全',
            'download_failed': '官网附件下载失败',
            'attribution_pending': '官网候选资料归属待确认',
        }[status]
    else:
        result = 'not_run'
        reason, task_id = '待查证官网资料', None
    return {
        'type': kind, 'label': label,
        'status': 'downloaded' if kind in current_types else 'not_run' if status == 'downloaded' else status or 'not_run',
        'associationDisclosure': {'status': disclosure_status, 'records': records},
        'officialResult': {'status': result, 'reason': reason, 'taskId': task_id},
    }


class ProductNotFoundError(Exception):
    pass


def company_owned_product_ids(database, company_id, product_ids):
    if not product_ids:
        return set()
    with database._connect() as connection, connection.cursor() as cursor:
        cursor.execute('SELECT id FROM product WHERE company_id=%s AND id IN %s',
                       (company_id, tuple(product_ids)))
        return {row['id'] for row in cursor.fetchall()}


def _company_conflict(company, company_name):
    if company.get('status') == 'conflict':
        return True
    names = [company.get('raw')]
    for field in ('evidence', 'candidates'):
        names.extend(entry.get('raw') if isinstance(entry, dict) else entry
                     for entry in (company.get(field) or []))
    return any(normalize_text(name) != normalize_text(company_name)
               for name in names if isinstance(name, str) and name.strip())


def _association_record_detail(row, evidence):
    return {
        'associationRecordId': row['association_record_id'], 'salesStatus': row['sales_status'],
        'salesStatusRaw': row['sales_status_raw'], 'saleDateRaw': row['sale_date_raw'],
        'statusFetchedAt': row['status_fetched_at'].replace(tzinfo=timezone.utc).isoformat(
            timespec='milliseconds').replace('+00:00', 'Z'),
        'sourceUrl': row['source_url'], 'categoryCode': row['category_code'],
        'categoryName': row['category_name'], 'officialProductCode': row['official_product_code'],
        'filingNumber': row['filing_number'], 'detailEvidence': evidence,
    }


def list_company_catalog_products(database, company_id, *, product_id=None, include_records=False):
    condition = 'WHERE p.company_id = %s'
    params = (company_id,)
    if product_id is not None:
        condition += ' AND p.id = %s'
        params += (product_id,)
    record_fields = (', r.sales_status, r.sales_status_raw, r.sale_date_raw, r.status_fetched_at, '
                     'r.category_code, r.category_name, r.official_product_code') if include_records else ''
    with database._connect() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                'SELECT p.id, COALESCE(p.confirmed_name, p.name) AS name, '
                'COALESCE(p.confirmed_sales_status, p.sales_status) AS salesStatus, c.name AS company_name, '
                'r.id AS index_record_id, r.association_record_id, r.source_url, r.filing_number, r.detail_evidence '
                + record_fields + ' '
                'FROM product p JOIN company c ON c.id = p.company_id '
                'LEFT JOIN product_index_record r ON r.product_id = p.id AND r.company_id = p.company_id '
                + condition + ' ORDER BY p.id, r.id',
                params,
            )
            rows = cursor.fetchall()
    products = {}
    for row in rows:
        product = products.setdefault(row['id'], {key: row[key] for key in ('id', 'name', 'salesStatus')})
        if row['index_record_id'] is None:
            continue
        detail = json.loads(row['detail_evidence']) if row['detail_evidence'] else {}
        if include_records:
            product.setdefault('associationRecords', []).append(
                _association_record_detail(row, detail if row['detail_evidence'] is not None else None),
            )
        filing = detail.get('filing') or {'status': 'missing'}
        raw = row['filing_number']
        index_code = normalize_filing_number(raw)
        if index_code and filing['status'] == 'missing':
            filing = {'status': 'structured_only', 'raw': raw, 'normalized': index_code,
                      'source_url': row['source_url']}
        elif index_code and filing.get('normalized') and index_code != filing['normalized']:
            filing = {'status': 'conflict', 'detailFiling': filing, 'indexRaw': raw,
                      'indexSourceUrl': row['source_url']}
        company = detail.get('company') or {}
        latest_company = (detail.get('latestAttempt') or {}).get('company') or {}
        if any(_company_conflict(evidence, row['company_name']) for evidence in (company, latest_company)):
            filing = {'status': 'company_conflict', 'detailFiling': filing}
        product.setdefault('filingEvidence', []).append({
            'termsno': row['association_record_id'], 'sourceUrl': row['source_url'],
            'company': company, 'latestCompany': latest_company, 'filing': filing,
        })
    return list(products.values())


class MySQLProductService(MySQLCompanyService):
    def __init__(self, database_url, crawl_database_url, *, published_ids=None):
        self.published_ids = published_ids
        super().__init__(database_url)
        self._crawl = MySQLCompanyService(crawl_database_url)

    def list_catalog_products(self, company_id, *, product_id=None, include_records=False):
        return list_company_catalog_products(self, company_id, product_id=product_id, include_records=include_records)

    def list_material_checks(self, company_id, *, product_id=None):
        product_database = qualified_database(self._crawl, self)
        sql = f"""SELECT s.product_id, s.type, s.status, s.reason, s.task_id
                  FROM product_document_status s JOIN {product_database}.product p ON p.id=s.product_id
                  WHERE p.company_id=%s"""
        args = (company_id,)
        if product_id is not None:
            sql += ' AND p.id=%s'
            args += (product_id,)
        by_product = defaultdict(dict)
        with self._crawl._connect() as connection, connection.cursor() as cursor:
            cursor.execute(sql, args)
            for row in cursor.fetchall():
                by_product[row['product_id']][row['type']] = row
        return dict(by_product)

    def count_by_category(self):
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute('SELECT category_code,COUNT(*) AS n FROM product GROUP BY category_code')
                return {row['category_code']: row['n'] for row in cursor.fetchall()}

    def illustration_candidate_ids(self):
        if self.published_ids is not None:
            return self.published_ids()
        # A caller with a custom reader has no pointer index. Do not exclude valid snapshots.
        return None

    def list(self, company_id=None, status=None, q=None, integration_status=None, limit=None, offset=None, material_type=None, material_status=None, product_id=None):
        sql = """SELECT p.*, c.name AS company_name,
            CASE WHEN p.integration_status IN ('completed', 'partial_failed') THEN
                CASE WHEN (SELECT COUNT(DISTINCT d.type) FROM document d WHERE d.product_id = p.id AND d.link_status = 'current' AND d.type IN ('clause','rate_table','cash_value_table','prospectus')) = 4
                    THEN 'completed' ELSE 'partial_failed' END
                ELSE p.integration_status END AS effective_integration_status
            FROM product p JOIN company c ON c.id = p.company_id"""
        args = []
        conditions = []
        if product_id is not None:
            conditions.append('p.id = %s')
            args.append(product_id)
        if company_id is not None:
            conditions.append('p.company_id = %s')
            args.append(company_id)
        if status is not None:
            if status in ('off_sale', 'disabled'):
                conditions.append("COALESCE(p.confirmed_sales_status, p.sales_status) IN (%s,'stopped')")
                args.append(status)
            else:
                conditions.append('COALESCE(p.confirmed_sales_status, p.sales_status) = %s')
                args.append(status)
        if q and q.strip():
            key = q.strip().removeprefix('#').strip()
            if key.isdecimal() and len(key) <= 20:
                conditions.append('p.id = %s')
                args.append(int(key))
            elif len(key) == 36 and key.count('-') == 4:
                conditions.append('p.association_record_id = %s')
                args.append(key)
            else:
                conditions.append('COALESCE(p.confirmed_name, p.name) LIKE %s')
                args.append('%' + q.strip() + '%')
        if material_status is not None:
            selected = (material_type,) if material_type else tuple(MATERIAL_LABELS)
            placeholders = ','.join(['%s'] * len(selected))
            with self._connect() as product_connection:
                with product_connection.cursor() as cursor:
                    cursor.execute(f"SELECT product_id, type FROM document WHERE product_id IS NOT NULL AND link_status = 'current' AND type IN ({placeholders})", selected)
                    links = {(row['product_id'], row['type']) for row in cursor.fetchall()}
            with self._crawl._connect() as crawl_connection:
                with crawl_connection.cursor() as cursor:
                    cursor.execute(f'SELECT product_id, type, status FROM product_document_status WHERE type IN ({placeholders})', selected)
                    statuses = cursor.fetchall()
            if material_status == 'not_run':
                covered = {}
                checked = {(row['product_id'], row['type']) for row in statuses if row['status'] != 'downloaded'}
                for product_id, kind in links | checked:
                    covered.setdefault(product_id, set()).add(kind)
                ids = {product_id for product_id, kinds in covered.items() if len(kinds) == len(selected)}
                if ids:
                    conditions.append('p.id NOT IN (' + ','.join(['%s'] * len(ids)) + ')')
                    args.extend(sorted(ids))
            else:
                ids = {product_id for product_id, _ in links} if material_status == 'downloaded' else {row['product_id'] for row in statuses if row['status'] == material_status and (material_status == 'attribution_pending' or (row['product_id'], row['type']) not in links)}
                if ids:
                    conditions.append('p.id IN (' + ','.join(['%s'] * len(ids)) + ')')
                    args.extend(sorted(ids))
                else:
                    conditions.append('FALSE')
        if conditions:
            sql += ' WHERE ' + ' AND '.join(conditions)
        if integration_status is not None:
            sql += ' HAVING effective_integration_status = %s'
            args.append(integration_status)
        sql += ' ORDER BY p.id DESC'
        if limit is not None:
            sql += ' LIMIT %s OFFSET %s'
            args.extend((limit, offset or 0))
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql, args)
                items = []
                for row in cursor.fetchall():
                    item = {}
                    for column, field in FIELDS.items():
                        value = row[column]
                        if isinstance(value, datetime):
                            value = value.replace(tzinfo=timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
                        item[field] = value
                    items.append(item)
                return items

    def get(self, product_id):
        items = self.list(product_id=product_id)
        if not items:
            raise ProductNotFoundError(product_id)
        with self._crawl._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute('SELECT type, status, reason, task_id FROM product_document_status WHERE product_id = %s', (product_id,))
                statuses = {row['type']: row for row in cursor.fetchall()}
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute('SELECT * FROM document WHERE product_id = %s ORDER BY updated_at DESC', (product_id,))
                documents = cursor.fetchall()
                cursor.execute('SELECT association_record_id,sales_status,sales_status_raw,sale_date_raw,status_fetched_at,source_url,category_code,category_name,official_product_code,filing_number,detail_evidence FROM product_index_record WHERE product_id=%s ORDER BY status_fetched_at DESC,id', (product_id,))
                association_records = cursor.fetchall()
        snapshots = []
        if documents:
            with self._crawl._connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute('SELECT * FROM document_snapshot WHERE document_id IN (' + ','.join(['%s'] * len(documents)) + ') ORDER BY id DESC', [doc['id'] for doc in documents])
                    snapshots = cursor.fetchall()
        sources = []
        for doc in documents:
            snapshot = next((row for row in snapshots if row['document_id'] == doc['id'] and product_id in json.loads(row['product_ids'])), None)
            fetched = snapshot['fetched_at'] if snapshot else doc['created_at']
            sources.append({
                'id': snapshot['id'] if snapshot else 0, 'documentId': doc['id'],
                'type': doc['type'], 'sourceUrl': doc['source_url'] or '',
                'downloadUrl': doc['download_url'] or '',
                'snapshotKey': snapshot['snapshot_key'] if snapshot else '',
                'fetchedAt': fetched.replace(tzinfo=timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z'),
                'linkStatus': doc['link_status'], 'mimeType': doc['mime_type'], 'size': doc['size'],
            })
        current_types = {row['type'] for row in sources if row['linkStatus'] == 'current'}
        items[0]['associationRecords'] = [
            _association_record_detail(row, json.loads(row['detail_evidence']) if row['detail_evidence'] is not None else None)
            for row in association_records
        ]
        items[0]['materials'] = [
            _material_detail(kind, label, current_types, statuses, items[0]['associationRecords'])
            for kind, label in MATERIAL_LABELS.items()
        ]
        items[0]['sources'] = [source for source in sources if source['linkStatus'] == 'current']
        items[0]['history'] = [source for source in sources if source['linkStatus'] == 'historical']
        return items[0]

    def update_correction(self, product_id, data):
        columns = {'name': 'confirmed_name', 'salesStatus': 'confirmed_sales_status', 'correctionNote': 'correction_note'}
        assignments = [columns[key] + ' = %s' for key in data]
        values = [data[key] for key in data]
        with self._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute('SELECT id FROM product WHERE id = %s', (product_id,))
                if cursor.fetchone() is None:
                    raise ProductNotFoundError(product_id)
                cursor.execute('UPDATE product SET ' + ', '.join(assignments) + ", confirmed_at = UTC_TIMESTAMP(), confirmed_by = 'internal-token', updated_at = UTC_TIMESTAMP() WHERE id = %s", values + [product_id])
        return self.get(product_id)
