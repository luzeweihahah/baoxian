import asyncio
import hashlib
import html
import json

import pymysql
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from .companies import MySQLCompanyService
from .database_helpers import qualified_database
from .document_status import has_newer_task, lock_task_and_check_cancelled, write_official_result
from .document_versions import ProductDocumentVersions
from .downloader import download_material, material_max_bytes
from .material_archive import read_pdf_members
from .official_identity import FORMAL_ATTACHMENT_TYPES
from .products import company_owned_product_ids


class ProductCompanyChangedError(Exception):
    pass

class DocumentIngestionService:
    def __init__(self, product_database_url, crawl_database_url, storage, download):
        self.product = MySQLCompanyService(product_database_url)
        self.crawl = MySQLCompanyService(crawl_database_url)
        self.storage = storage
        self.download = download

    def _find_document(self, digest, kind, product_id):
        with self.product._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute('SELECT * FROM document WHERE sha256=%s AND type=%s AND product_id <=> %s LIMIT 1', (digest, kind, product_id))
                return cursor.fetchone()

    def _insert_document(self, digest, storage_key, downloaded, candidate, product_id):
        filename = candidate.get('originalFilename') or urlsplit(candidate['downloadUrl']).path.rsplit('/', 1)[-1] or None
        check_owner = product_id is not None and 'verifiedCompanyId' in candidate
        with self.product._connect() as connection:
            with connection.cursor() as cursor:
                if check_owner:
                    connection.begin()
                    cursor.execute('SELECT id FROM product WHERE id=%s AND company_id=%s FOR UPDATE',
                                   (product_id, candidate['verifiedCompanyId']))
                    if cursor.fetchone() is None:
                        raise ProductCompanyChangedError()
                # A new product row becomes current only after evidence retention and version selection.
                link_status = 'historical' if product_id is not None or candidate.get('versionStatus') == 'historical' else 'current'
                cursor.execute('INSERT INTO document (product_id,type,link_status,sha256,filename,mime_type,size,storage_key,source_url,download_url,page_title) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)', (product_id, candidate['type'], link_status, digest, filename, downloaded['contentType'], len(downloaded['body']), storage_key, candidate.get('officialProductUrl'), candidate['downloadUrl'], candidate['title']))
                document_id = cursor.lastrowid
                cursor.execute('SELECT * FROM document WHERE id=%s', (document_id,))
                document = cursor.fetchone()
                if check_owner:
                    connection.commit()
                return document

    def _snapshot(self, task_id, document_id, candidate, snapshot_key):
        with self.crawl._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute('INSERT INTO document_snapshot (task_id,document_id,product_ids,source_url,download_url,snapshot_key,snapshot_kind,page_title,supporting_text,fetched_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP())', (task_id, document_id, json.dumps(candidate['productIds']), candidate['sourcePageUrl'], candidate['downloadUrl'], snapshot_key, candidate.get('snapshotKind', 'webpage'), candidate['title'], candidate.get('sourceText')))
                return cursor.lastrowid

    def _link_existing(self, product_id, document_id, candidate, task_id, *, source_id=None):
        product_database = qualified_database(self.crawl, self.product)
        with self.crawl._connect() as connection:
            try:
                connection.begin()
                with connection.cursor() as cursor:
                    cancelled = lock_task_and_check_cancelled(cursor, task_id)
                    versions = ProductDocumentVersions(cursor, product_database)
                    product = versions.lock_product(product_id)
                    if 'verifiedCompanyId' in candidate and (
                        not product or product['company_id'] != candidate['verifiedCompanyId']
                    ):
                        raise ProductCompanyChangedError()
                    if not product:
                        raise ValueError('指定产品不存在')
                    snapshot = None
                    if source_id is not None:
                        cursor.execute('SELECT * FROM document_snapshot WHERE id=%s FOR UPDATE', (source_id,))
                        snapshot = cursor.fetchone()
                    original = versions.lock_document(document_id)
                    if original is None:
                        raise ValueError('文件不存在')
                    # Original and source retention can finish after cancellation.
                    status = versions.assign(
                        product, original, snapshot, candidate, task_id, automatic=True,
                        publish_result=not cancelled,
                    )
                connection.commit()
                return status
            except BaseException:
                connection.rollback()
                raise

    def _record_failure(self, company_id, product_id, task_id, candidate, reason, message):
        with self.crawl._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            try:
                cursor.execute('INSERT INTO document_failure (task_id,company_id,product_id,type,title,download_url,source_page_url,reason,message) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)', (task_id, company_id, product_id, candidate['type'], candidate['title'], candidate['downloadUrl'], candidate['sourcePageUrl'], reason, message))
                failure_id = cursor.lastrowid
                if product_id is not None:
                    status = 'attribution_pending' if reason == 'identity_changed' else 'download_failed'
                    self._write_product_result(
                        cursor, product_id, candidate['type'], status, task_id,
                        f'{reason}: {message}', candidate.get('verifiedCompanyId'),
                    )
                connection.commit()
                return failure_id
            except BaseException:
                connection.rollback()
                raise

    async def download_candidate(self, url, *, retry_attempts=1, request_timeout_ms=30000, material_type=None):
        return await download_material(self.download, url, retry_attempts=retry_attempts,
                                       request_timeout_ms=request_timeout_ms, material_type=material_type)

    async def ingest_candidate(self, company_id, candidate, *, product_id=None, task_id=None, retry_attempts=1,
                               request_timeout_ms=30000, downloaded=None):
        if downloaded is None:
            downloaded = await self.download_candidate(
                candidate['downloadUrl'], retry_attempts=retry_attempts, request_timeout_ms=request_timeout_ms,
                material_type=candidate['type'],
            )
        if 'verifiedCompanyId' in candidate:
            ids = set(candidate['productIds'])
            owned = await asyncio.to_thread(company_owned_product_ids, self.product, company_id, ids)
            if owned != ids:
                raise ProductCompanyChangedError()
        if not downloaded['ok']:
            failure = {'status': 'failed', 'reason': downloaded['reason'], 'message': downloaded['message']}
            for field in ('maxBytes', 'declaredBytes', 'receivedBytes'):
                if field in downloaded:
                    failure[field] = downloaded[field]
            if downloaded['reason'] != 'cancelled':
                failure['failureId'] = await asyncio.to_thread(
                    self._record_failure, company_id, product_id, task_id, candidate, downloaded['reason'], downloaded['message'],
                )
            return failure
        if downloaded.get('format') == 'zip':
            return await self._ingest_archive(company_id, candidate, downloaded, product_id, task_id)
        digest = hashlib.sha256(downloaded['body']).hexdigest()
        if candidate.get('expectedSha256', digest) != digest:
            return await self._identity_changed(company_id, candidate, product_id, task_id, digest)
        return await self._store_original(candidate, downloaded, digest, product_id, task_id)

    async def _identity_changed(self, company_id, candidate, product_id, task_id, digest):
        reason, message = 'identity_changed', '下载条款的哈希与归属核验时不同'
        failure_id = await asyncio.to_thread(
            self._record_failure, company_id, product_id, task_id, candidate, reason, message,
        )
        return {'status': 'failed', 'reason': reason, 'message': message, 'failureId': failure_id,
                'actualSha256': digest}

    async def _ingest_archive(self, company_id, candidate, downloaded, product_id, task_id):
        digest = hashlib.sha256(downloaded['body']).hexdigest()
        members, issues = await asyncio.to_thread(read_pdf_members, downloaded['body'], material_max_bytes(candidate['type']))
        typed_single_pdf = len(members) == 1 and not issues and candidate['type'] in FORMAL_ATTACHMENT_TYPES
        source_members = [member.metadata() for member in members]
        expected = candidate.get('expectedSha256')
        actual = source_members[0]['sha256'] if typed_single_pdf else digest
        if expected is not None and (not typed_single_pdf or actual != expected):
            return await self._identity_changed(company_id, candidate, product_id, task_id, actual)

        evidence = {'companyId': company_id, 'archiveSha256': digest, 'sizeBytes': len(downloaded['body']),
                    'finalUrl': downloaded.get('finalUrl') or candidate['downloadUrl'],
                    'disclosedType': candidate['type'], 'versionStatus': candidate.get('versionStatus'),
                    'sourceRef': candidate.get('sourceRef'), 'attachmentRef': candidate.get('attachmentRef')}
        archive_candidate = {**candidate, 'type': 'archive', 'shared': False, 'originalFilename': f'{digest}.zip',
                             'archiveEvidence': {**evidence, 'members': source_members, 'issues': issues}}
        archive = await self._store_original(archive_candidate, downloaded, digest, None, task_id, extension='zip')

        receipts = []
        for member, metadata in zip(members, source_members):
            filename = PurePosixPath(member.name).name
            member_candidate = {**candidate, 'type': candidate['type'] if typed_single_pdf else 'other_material',
                                'shared': typed_single_pdf and candidate.get('shared'),
                                'originalFilename': filename if len(filename) <= 512 else f"{metadata['sha256']}.pdf",
                                'archiveEvidence': {**evidence, 'archiveDocumentId': archive['documentId'],
                                                    'archiveSourceId': archive['sourceId'], 'member': metadata}}
            receipt = await self._store_original(member_candidate, {'body': member.body, 'contentType': 'application/pdf'},
                                                 metadata['sha256'], product_id if typed_single_pdf else None, task_id)
            receipts.append({**receipt, **metadata})
        result = receipts[0] if typed_single_pdf else {**archive, 'archiveOnly': True}
        result = {**result, 'archive': {**archive, **evidence, 'issues': issues}, 'archiveMembers': receipts}
        if issues:
            reason = 'archive_incomplete'
            message = '已留存原压缩包，成员核验未完成：' + ', '.join(issue['reason'] for issue in issues)
            failure_id = await asyncio.to_thread(
                self._record_failure, company_id, product_id, task_id, candidate, reason, message,
            )
            return {**result, 'status': 'failed', 'reason': reason, 'message': message, 'failureId': failure_id}
        return result

    async def _store_original(self, candidate, downloaded, digest, product_id, task_id, *, extension='pdf'):
        key = f'documents/{digest}.{extension}'
        lookup_product_id = product_id if product_id is not None else (candidate['productIds'][0] if candidate.get('shared') and candidate.get('productIds') else None)
        document = await asyncio.to_thread(self._find_document, digest, candidate['type'], lookup_product_id)
        if document is None:
            await self.storage.put(key, downloaded['body'], downloaded['contentType'])
            try:
                document = await asyncio.to_thread(self._insert_document, digest, key, downloaded, candidate, product_id)
            except pymysql.IntegrityError as error:
                if error.args[0] != 1062:
                    raise
                document = await asyncio.to_thread(self._find_document, digest, candidate['type'], product_id)
                if document is None:
                    raise
        if not document['source_url'] and candidate.get('officialProductUrl'):
            def update_source():
                with self.product._connect() as connection:
                    with connection.cursor() as cursor:
                        cursor.execute("UPDATE document SET source_url=%s WHERE id=%s AND (source_url IS NULL OR source_url='')",
                                       (candidate['officialProductUrl'], document['id']))
            await asyncio.to_thread(update_source)
        snapshot_html = candidate['snapshotHtml']
        if candidate.get('matchEvidence'):
            evidence = json.dumps(candidate['matchEvidence'], ensure_ascii=False, sort_keys=True)
            snapshot_html += '\n<pre data-kind="identity-evidence">' + html.escape(evidence) + '</pre>'
        if candidate.get('archiveEvidence'):
            evidence = json.dumps(candidate['archiveEvidence'], ensure_ascii=False, sort_keys=True)
            snapshot_html += '\n<pre data-kind="archive-evidence">' + html.escape(evidence) + '</pre>'
        snapshot_body = snapshot_html.encode('utf-8')
        snapshot_key = f"snapshots/{hashlib.sha256(snapshot_body).hexdigest()}.html"
        await self.storage.put(snapshot_key, snapshot_body, 'text/html; charset=utf-8')
        source_id = await asyncio.to_thread(self._snapshot, task_id, document['id'], candidate, snapshot_key)
        receipt = {'status': 'stored', 'documentId': document['id'], 'sourceId': source_id, 'sha256': digest}
        if product_id is not None:
            receipt['versionStatus'] = await asyncio.to_thread(
                self._link_existing, product_id, document['id'], candidate, task_id,
            )
        return receipt

    async def link_to_product(self, product_id, document_id, source_id, candidate, *, task_id=None):
        return await asyncio.to_thread(
            self._link_existing, product_id, document_id, candidate, task_id, source_id=source_id,
        )

    def _write_product_result(self, cursor, product_id, kind, status, task_id, reason, company_id):
        if lock_task_and_check_cancelled(cursor, task_id):
            return
        integration_task_id = None
        if task_id is not None or company_id is not None:
            database = qualified_database(self.crawl, self.product)
            product = ProductDocumentVersions(cursor, database).lock_product(product_id)
            if not product or (company_id is not None and product['company_id'] != company_id):
                return
            integration_task_id = product['integration_last_task_id']
        write_official_result(cursor, product_id, kind, status, task_id, reason,
                              integration_task_id=integration_task_id)

    def _mark_status(self, product_id, kind, status, task_id, reason, company_id):
        with self.crawl._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            self._write_product_result(cursor, product_id, kind, status, task_id, reason, company_id)
            connection.commit()

    async def mark_not_found(self, product_id, kind, task_id=None, *, catalog_proof=None, company_id=None):
        await asyncio.to_thread(self._mark_status, product_id, kind, 'not_found', task_id, catalog_proof, company_id)

    async def mark_search_failed(self, product_id, kind, task_id=None, reason=None, *, company_id=None):
        await asyncio.to_thread(self._mark_status, product_id, kind, 'search_failed', task_id, reason, company_id)

    async def mark_download_failed(self, product_id, kind, task_id=None, reason=None, *, company_id=None):
        await asyncio.to_thread(self._mark_status, product_id, kind, 'download_failed', task_id, reason, company_id)

    async def mark_attribution_pending(self, product_id, kind, task_id=None, reason=None, *, company_id=None):
        await asyncio.to_thread(self._mark_status, product_id, kind, 'attribution_pending', task_id, reason, company_id)

    async def set_product_integration_status(self, product_id, status, task_id=None, reason=None, *, company_id=None):
        def update():
            with self.product._connect() as connection, connection.cursor() as cursor:
                connection.begin()
                if task_id is not None:
                    crawl_database = qualified_database(self.product, self.crawl)
                    if lock_task_and_check_cancelled(cursor, task_id, task_table=f'{crawl_database}.crawl_task'):
                        return
                cursor.execute('SELECT company_id,integration_status,integration_last_task_id FROM product WHERE id=%s FOR UPDATE',
                               (product_id,))
                product = cursor.fetchone()
                if product is None or has_newer_task(product['integration_last_task_id'], task_id):
                    return
                if company_id is not None and (product['company_id'] != company_id
                        or product['integration_status'] != 'running' or product['integration_last_task_id'] != task_id):
                    return
                final_status, final_reason = status, reason
                if status in ('completed', 'partial_failed'):
                    cursor.execute("SELECT DISTINCT type FROM document WHERE product_id=%s AND link_status='current'", (product_id,))
                    present = {row['type'] for row in cursor.fetchall()}
                    complete = all(kind in present for kind in ('clause', 'rate_table', 'cash_value_table', 'prospectus'))
                    final_status = 'completed' if complete else 'partial_failed'
                    if not complete and not reason:
                        final_reason = '四类资料尚未齐全'
                cursor.execute('UPDATE product SET integration_status=%s,integration_status_reason=%s,'
                               'integration_last_task_id=%s,integration_status_updated_at=UTC_TIMESTAMP(),'
                               'updated_at=UTC_TIMESTAMP() WHERE id=%s', (final_status, final_reason, task_id, product_id))
                connection.commit()
        await asyncio.to_thread(update)

    async def begin_product_integration(self, product_id, task_id, *, company_id=None):
        def begin():
            crawl_database = qualified_database(self.product, self.crawl)
            with self.product._connect() as connection:
                try:
                    connection.begin()
                    with connection.cursor() as cursor:
                        cursor.execute(f'SELECT status,scope FROM {crawl_database}.crawl_task WHERE id=%s FOR UPDATE', (task_id,))
                        task = cursor.fetchone()
                        if task is None or task['status'] in ('cancelled', 'completed'):
                            connection.rollback()
                            return None
                        cursor.execute('SELECT company_id,integration_status,integration_status_reason,'
                                       'integration_last_task_id,integration_status_updated_at FROM product WHERE id=%s FOR UPDATE',
                                       (product_id,))
                        previous = cursor.fetchone()
                        if (previous is not None and (company_id is None or previous['company_id'] == company_id)
                                and not has_newer_task(previous['integration_last_task_id'], task_id)):
                            previous.pop('company_id')
                            scope = json.loads(task['scope']) if isinstance(task['scope'], str) else task['scope']
                            snapshots = scope.setdefault('_integrationBefore', {})
                            key = str(product_id)
                            if previous['integration_status'] == 'running' and previous['integration_last_task_id'] == task_id and key in snapshots:
                                previous = snapshots[key]
                            else:
                                previous = dict(previous)
                                timestamp = previous['integration_status_updated_at']
                                if timestamp is not None: previous['integration_status_updated_at'] = str(timestamp)
                                snapshots[key] = previous
                            cursor.execute(f'UPDATE {crawl_database}.crawl_task SET scope=%s WHERE id=%s', (json.dumps(scope, ensure_ascii=False), task_id))
                            cursor.execute("UPDATE product SET integration_status='running',integration_status_reason=NULL,integration_last_task_id=%s,integration_status_updated_at=UTC_TIMESTAMP(),updated_at=UTC_TIMESTAMP() WHERE id=%s", (task_id, product_id))
                        else:
                            previous = None
                    connection.commit()
                    return previous
                except BaseException:
                    connection.rollback()
                    raise
        return await asyncio.to_thread(begin)

    async def restore_product_integration(self, product_id, task_id, previous):
        def restore():
            with self.product._connect() as connection:
                with connection.cursor() as cursor:
                    cursor.execute("UPDATE product SET integration_status=%s,integration_status_reason=%s,integration_last_task_id=%s,integration_status_updated_at=%s,updated_at=UTC_TIMESTAMP() WHERE id=%s AND integration_status='running' AND integration_last_task_id=%s", (previous['integration_status'], previous['integration_status_reason'], previous['integration_last_task_id'], previous['integration_status_updated_at'], product_id, task_id))
        await asyncio.to_thread(restore)
