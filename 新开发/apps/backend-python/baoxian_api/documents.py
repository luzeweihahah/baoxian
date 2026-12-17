import asyncio
from collections import deque
from hashlib import sha256
import json
import logging
from weakref import WeakValueDictionary

from .companies import MySQLCompanyService
from .database_helpers import qualified_database
from .products import ProductNotFoundError
from .tasks import public_row


class DocumentNotFoundError(Exception): pass
class DocumentSourceNotFoundError(Exception): pass
class DocumentOriginalIntegrityError(Exception): pass
class UnsupportedNumericDocumentError(Exception): pass
class NumericLayoutError(Exception): pass
class UnsupportedTextDocumentError(Exception): pass
class TextLayoutError(Exception): pass
class SavedLayoutNotFoundError(Exception): pass
class UnsupportedLayoutDocumentError(Exception): pass
class LayoutStorageError(Exception): pass


NUMERIC_LAYOUT_TYPES = {'rate_table': 'premium_rate', 'cash_value_table': 'cash_value'}
TEXT_LAYOUT_TYPES = {'clause': 'terms', 'prospectus': 'brochure'}
LAYOUT_TYPES = NUMERIC_LAYOUT_TYPES | TEXT_LAYOUT_TYPES
LAYOUT_STORAGE_VERSION = 'v1'
DOCUMENT_FIELDS = 'id,type,mime_type,sha256,storage_key'
logger = logging.getLogger(__name__)


def _is_pdf(mime_type):
    return (mime_type or '').partition(';')[0].strip().lower() == 'application/pdf'


def _layout_key(row):
    return f'layouts/{LAYOUT_STORAGE_VERSION}/{row["id"]}/{row["type"]}/{row["sha256"]}.json'


def _check_saved_layout(body, row):
    from .numeric_pdf.common import stable_hash

    try:
        layout = json.loads(body)
    except ValueError as error:
        raise LayoutStorageError('已保存的解析结果损坏，请重新解析') from error
    version = stable_hash(['document-version-v1', str(row['id']), row['sha256']])
    kind = row['type']
    schema = 'mapping-input-v1' if kind in NUMERIC_LAYOUT_TYPES else 'document-content-v1'
    if (not isinstance(layout, dict) or layout.get('schema') != schema
            or layout.get('source_sha256') != row['sha256']
            or layout.get('document_version_id') != version
            or layout.get('document_type') != LAYOUT_TYPES.get(kind)
            or not isinstance(layout.get('pages'), list)
            or (kind in NUMERIC_LAYOUT_TYPES and not isinstance(layout.get('tables'), list))):
        raise LayoutStorageError('已保存的解析结果与资料版本不符，请重新解析')
    return layout


def _layout_status(layout):
    if 'status' in layout:
        return layout['status']
    tables = layout['tables']
    if not tables or any(table['structure_status'] != 'complete'
                         or table.get('continuation_status') == 'ambiguous' for table in tables):
        return 'completed_with_warnings'
    return 'completed'


def _parse_numeric_layout(body, document_id, document_type, digest):
    from pdfminer.pdfexceptions import PDFException
    from pypdf.errors import PyPdfError

    from .numeric_pdf.common import stable_hash
    from .numeric_pdf.compact_native import extract_mapping_input

    version = stable_hash(['document-version-v1', str(document_id), digest])
    try:
        return extract_mapping_input(body, version, document_type, expected_source_sha256=digest)
    except ValueError as error:
        reason = str(error)
        if reason not in (
            'file_hash_mismatch', 'encrypted_pdf_not_supported', 'compact_native_page_count_invalid',
            'pdf_page_count_mismatch', 'compact_native_page_needs_ocr',
            'invalid_temporary_cell_span', 'overlapping_temporary_cells',
        ):
            reason = 'invalid_pdf_layout'
        raise NumericLayoutError(reason) from error
    except (PyPdfError, PDFException) as error:
        raise NumericLayoutError('invalid_pdf') from error


def _parse_text_layout(body, document_id, document_type, digest):
    from pdfminer.pdfexceptions import PDFException
    from pypdf.errors import PyPdfError

    from .numeric_pdf.text_document import parse_text_document

    try:
        return parse_text_document(body, document_id, document_type, digest)
    except (PyPdfError, PDFException) as error:
        raise TextLayoutError('invalid_pdf') from error
    except ValueError as error:
        raise TextLayoutError(str(error)) from error


class DocumentService:
    def __init__(self, product_database_url, crawl_database_url, storage):
        self.product = MySQLCompanyService(product_database_url)
        self.crawl = MySQLCompanyService(crawl_database_url)
        self.storage = storage
        self._layout_locks = WeakValueDictionary()
        self._validated_saved_layouts = deque(maxlen=32)

    def _query(self, database, sql, args):
        with database._connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql, args)
                return cursor.fetchall()

    async def get_file(self, document_id):
        rows = await asyncio.to_thread(self._query, self.product, 'SELECT id,storage_key,mime_type,filename FROM document WHERE id=%s', (document_id,))
        if not rows: raise DocumentNotFoundError(document_id)
        row = rows[0]
        obj = await self.storage.get(row['storage_key'])
        return {'body': obj['body'], 'contentType': row['mime_type'], 'filename': row['filename'] or f'document-{document_id}.pdf'}

    async def _layout_document(self, document_id):
        sql = f'SELECT {DOCUMENT_FIELDS} FROM document WHERE id=%s'
        rows = await asyncio.to_thread(self._query, self.product, sql, (document_id,))
        if not rows:
            raise DocumentNotFoundError(document_id)
        return rows[0]

    async def _extract_layout(self, row, parser, document_type):
        obj = await self.storage.get(row['storage_key'])
        return await asyncio.to_thread(parser, obj['body'], row['id'], document_type, row['sha256'])

    async def get_numeric_layout(self, document_id):
        row = await self._layout_document(document_id)
        if row['type'] not in NUMERIC_LAYOUT_TYPES or not _is_pdf(row['mime_type']):
            raise UnsupportedNumericDocumentError(document_id)
        return await self._extract_layout(row, _parse_numeric_layout, NUMERIC_LAYOUT_TYPES[row['type']])

    async def get_parsed_content(self, document_id, *, prefer_saved=False):
        row = await self._layout_document(document_id)
        if row['type'] not in TEXT_LAYOUT_TYPES or not _is_pdf(row['mime_type']):
            raise UnsupportedTextDocumentError(document_id)
        if prefer_saved:
            from .numeric_pdf.common import stable_hash

            key = _layout_key(row)
            if await self._storage_call(self.storage.exists, key):
                try:
                    layout = await asyncio.to_thread(json.loads, await self._read_saved_layout(key))
                except ValueError:
                    layout = None
                version = stable_hash(['document-version-v1', str(document_id), row['sha256']])
                if (isinstance(layout, dict) and layout.get('schema') == 'document-content-v1'
                        and layout.get('document_id') == document_id and layout.get('source_sha256') == row['sha256']
                        and layout.get('document_version_id') == version
                        and layout.get('document_type') == TEXT_LAYOUT_TYPES[row['type']]
                        and type(layout.get('page_count')) is int and isinstance(layout.get('status'), str)
                        and all(isinstance(layout.get(field), list) for field in ('pages', 'sections', 'chunks'))):
                    return layout
            original = await self._storage_call(self.storage.get, row['storage_key'])
            return await asyncio.to_thread(_parse_text_layout, original['body'], document_id,
                                           TEXT_LAYOUT_TYPES[row['type']], row['sha256'])
        return await self._extract_layout(row, _parse_text_layout, TEXT_LAYOUT_TYPES[row['type']])

    async def _current_layout_documents(self, product_id):
        fields = ','.join('d.' + field for field in DOCUMENT_FIELDS.split(','))
        marks = ','.join(['%s'] * len(LAYOUT_TYPES))
        sql = (f'SELECT {fields} FROM product p LEFT JOIN document d ON d.product_id=p.id '
               f"AND d.link_status='current' AND d.type IN ({marks}) "
               "AND LOWER(TRIM(SUBSTRING_INDEX(d.mime_type, ';', 1)))='application/pdf' "
               'WHERE p.id=%s ORDER BY d.id')
        rows = await asyncio.to_thread(self._query, self.product, sql, (*LAYOUT_TYPES, product_id))
        if not rows:
            raise ProductNotFoundError(product_id)
        return [row for row in rows if row['id'] is not None]

    async def _storage_call(self, method, *args):
        try:
            return await method(*args)
        except Exception as error:
            logger.exception('Layout object operation failed: %s', args[0])
            raise LayoutStorageError('对象存储暂不可用或无法读写解析结果') from error

    async def list_saved_layouts(self, product_id):
        rows = await self._current_layout_documents(product_id)
        return [{'documentId': row['id'], 'type': row['type']} for row in rows
                if await self._storage_call(self.storage.exists, _layout_key(row))]

    async def _read_saved_layout(self, key):
        obj = await self._storage_call(self.storage.get, key)
        return obj['body']

    async def _reuse_saved_layout(self, key, summarize):
        body = await self._read_saved_layout(key)
        status = _layout_status(await asyncio.to_thread(json.loads, body)) if summarize else None
        return 'reused', body, status

    def _layout_lock(self, key):
        return self._layout_locks.setdefault(key, asyncio.Lock())

    async def get_saved_layout(self, document_id):
        row = await self._layout_document(document_id)
        key = _layout_key(row)
        obj = await self._storage_call(self.storage.get_if_present, key)
        if obj is None:
            raise SavedLayoutNotFoundError(document_id)
        body = obj['body']
        # The official key can be replaced by a reparse. Cache validation only
        # for the exact bytes fetched under the current document metadata.
        snapshot = (key, sha256(body).digest())
        if snapshot not in self._validated_saved_layouts:
            await asyncio.to_thread(_check_saved_layout, body, row)
            self._validated_saved_layouts.append(snapshot)
        return body

    async def _save_partial_or_failed_layout(self, key, body, kind, status):
        while True:
            existing = await self._storage_call(self.storage.get_if_present, key)
            if existing is None:
                if await self._storage_call(self.storage.put_if_absent, key, body, 'application/json'):
                    return
                continue

            layout = await asyncio.to_thread(json.loads, existing['body'])
            if layout.get('status') != 'failed':
                if kind in NUMERIC_LAYOUT_TYPES:
                    raise NumericLayoutError('numeric_ocr_partial_previous_layout_retained')
                reason = ('本次未能解析任何页面' if status == 'failed' else '本次仅解析了部分页面')
                raise TextLayoutError(f'{reason}，已保留之前的结果')
            if await self._storage_call(self.storage.put_if_match, key, body, 'application/json', existing['etag']):
                return

    async def _parse_and_save(self, row, force, summarize=False):
        kind = row['type']
        if kind not in LAYOUT_TYPES or not _is_pdf(row['mime_type']):
            raise UnsupportedLayoutDocumentError(row['id'])
        key = _layout_key(row)
        async with self._layout_lock(key):
            if not force and await self._storage_call(self.storage.exists, key):
                return await self._reuse_saved_layout(key, summarize)
            source = await self._storage_call(self.storage.get, row['storage_key'])
            parser = _parse_numeric_layout if kind in NUMERIC_LAYOUT_TYPES else _parse_text_layout
            layout = await asyncio.to_thread(parser, source['body'], row['id'], LAYOUT_TYPES[kind], row['sha256'])
            if kind in NUMERIC_LAYOUT_TYPES and layout.get('status') == 'failed':
                reason = next((page['ocr']['error'] for page in layout['pages']
                               if page.get('ocr', {}).get('error')), None)
                if reason is None:
                    reason = next((reason for page in layout['pages'] for reason in page['review_reasons']
                                   if reason in ('ocr_no_text_detected', 'ocr_no_additional_text', 'ocr_grid_missing')), None)
                raise NumericLayoutError(reason or 'numeric_ocr_no_usable_grid')
            status = layout.get('status')
            body = await asyncio.to_thread(lambda: json.dumps(layout, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            if force and status in ('partial', 'failed'):
                await self._save_partial_or_failed_layout(key, body, kind, status)
            elif force:
                await self._storage_call(self.storage.put, key, body, 'application/json')
            elif not await self._storage_call(self.storage.put_if_absent, key, body, 'application/json'):
                return await self._reuse_saved_layout(key, summarize)
            return 'saved', body, _layout_status(layout) if summarize else None

    async def parse_document(self, document_id, force=False):
        row = await self._layout_document(document_id)
        _, body, _ = await self._parse_and_save(row, force)
        return body

    async def parse_association_attachments(self, attachments):
        """Process trusted, already retained association attachments without collection."""
        from .association_layouts import parse_attachments

        return await parse_attachments(self, attachments)

    async def get_association_layout(self, evidence_key):
        from .association_layouts import read_layout

        return await read_layout(self, evidence_key)

    async def parse_product_documents(self, product_id):
        items = []
        for row in await self._current_layout_documents(product_id):
            item = {'documentId': row['id'], 'type': row['type']}
            try:
                state, _, status = await self._parse_and_save(row, force=False, summarize=True)
                item.update(state=state, layoutStatus=status)
            except (NumericLayoutError, TextLayoutError, LayoutStorageError) as error:
                item.update(state='failed', reason=str(error))
            except Exception:
                logger.exception('Could not parse document %s', row['id'])
                item.update(state='failed', reason='解析失败，请重试')
            items.append(item)
        return items

    async def list_sources(self, document_id):
        sql = 'SELECT id,document_id,task_id,snapshot_kind,source_url,download_url,snapshot_key,page_title,supporting_text,fetched_at FROM document_snapshot WHERE document_id=%s'
        return [public_row(row) for row in await asyncio.to_thread(self._query, self.crawl, sql, (document_id,))]

    async def list_task_snapshots(self, task_id):
        sql = 'SELECT id,document_id,task_id,snapshot_kind,source_url,download_url,snapshot_key,page_title,supporting_text,fetched_at FROM document_snapshot WHERE task_id=%s ORDER BY id DESC'
        return [public_row(row) for row in await asyncio.to_thread(self._query, self.crawl, sql, (task_id,))]

    async def _task_material_sources(self, task_id, source_id=None):
        product_database = qualified_database(self.crawl, self.product)
        sql = f"""SELECT s.id AS source_id, s.task_id, s.document_id, s.product_ids, s.source_url,
                         s.download_url, s.fetched_at, s.snapshot_key, s.snapshot_kind, s.page_title,
                         s.supporting_text, d.product_id, d.type, d.link_status, d.sha256,
                         d.storage_key, d.filename, d.mime_type, d.size
                  FROM document_snapshot s LEFT JOIN {product_database}.document d ON d.id=s.document_id
                  WHERE s.task_id=%s"""
        args = (task_id,)
        if source_id is not None:
            sql += ' AND s.id=%s'
            args += (source_id,)
        rows = await asyncio.to_thread(self._query, self.crawl, sql + ' ORDER BY s.id', args)
        for row in rows:
            row['product_ids'] = json.loads(row['product_ids'])
        return [public_row(row) for row in rows]

    async def list_task_material_sources(self, task_id):
        return await self._task_material_sources(task_id)

    async def list_product_material_sources(self, company_id, product_id=None):
        """Read linked originals and unassigned originals retained by the company's tasks."""
        return await self._product_material_sources(company_id, product_id=product_id)

    async def _product_material_sources(self, company_id, *, product_id=None, document_id=None):
        product_database = qualified_database(self.crawl, self.product)
        sql = f"""SELECT d.id AS document_id, d.product_id, d.type, d.link_status, d.sha256,
                         d.storage_key, d.filename, d.mime_type, d.size,
                         d.source_url AS product_url, COALESCE(s.download_url,d.download_url) AS download_url,
                         s.id AS source_id, s.task_id, s.product_ids,
                         COALESCE(s.source_url,d.source_url) AS source_url, s.snapshot_key, s.snapshot_kind,
                         COALESCE(s.page_title,d.page_title) AS page_title, s.supporting_text,
                         COALESCE(s.fetched_at,d.created_at) AS fetched_at
                  FROM {product_database}.document d
                  LEFT JOIN {product_database}.product p ON d.product_id=p.id
                  LEFT JOIN document_snapshot s ON s.document_id=d.id
                  LEFT JOIN crawl_task t ON t.id=s.task_id AND d.product_id IS NULL
                  WHERE (p.company_id=%s OR (d.product_id IS NULL AND t.scope->'$.company.id'=%s))"""
        args = (company_id, company_id)
        if product_id is not None:
            sql += ' AND (p.id=%s OR (d.product_id IS NULL AND JSON_CONTAINS(s.product_ids, CAST(%s AS JSON))))'
            args += (product_id, str(product_id))
        if document_id is not None:
            sql += ' AND d.id=%s'
            args += (document_id,)
        rows = await asyncio.to_thread(self._query, self.crawl, sql + ' ORDER BY d.id,s.id', args)
        for row in rows:
            row['product_ids'] = json.loads(row['product_ids']) if row['product_ids'] is not None else []
        return [public_row(row) for row in rows]

    async def get_task_material_original(self, task_id, source_id):
        rows = await self._task_material_sources(task_id, source_id)
        if not rows:
            raise DocumentSourceNotFoundError(source_id)
        source = rows[0]
        if not source['storageKey']:
            raise DocumentNotFoundError(source['documentId'])
        return {**await self._read_material_original(source, source_id), 'source': source}

    async def get_product_material_original(self, company_id, document_id):
        rows = await self._product_material_sources(company_id, document_id=document_id)
        if not rows:
            raise DocumentNotFoundError(document_id)
        return await self._read_material_original(rows[0], document_id)

    async def _read_material_original(self, source, reference_id):
        obj = await self.storage.get(source['storageKey'])
        if sha256(obj['body']).hexdigest() != source['sha256']:
            raise DocumentOriginalIntegrityError(reference_id)
        return {'body': obj['body'], 'contentType': source['mimeType'],
                'filename': source['filename']}

    async def get_snapshot(self, source_id):
        rows = await asyncio.to_thread(self._query, self.crawl, 'SELECT snapshot_key FROM document_snapshot WHERE id=%s', (source_id,))
        if not rows: raise DocumentSourceNotFoundError(source_id)
        obj = await self.storage.get(rows[0]['snapshot_key'])
        return obj['body'].decode('utf-8', errors='replace')

    async def list_failures(self, task_id=None, company_id=None, product_id=None, limit=100):
        filters = [('task_id', task_id), ('company_id', company_id), ('product_id', product_id)]
        conditions = [(column, value) for column, value in filters if value is not None]
        sql = 'SELECT * FROM document_failure'
        if conditions:
            sql += ' WHERE ' + ' AND '.join(column + '=%s' for column, _ in conditions)
        sql += ' ORDER BY id DESC'
        args = tuple(value for _, value in conditions)
        if limit is not None:
            sql += ' LIMIT %s'
            args += (limit,)
        rows = await asyncio.to_thread(self._query, self.crawl, sql, args)
        async def names(table, ids):
            if not ids: return {}
            sql = 'SELECT id,name FROM ' + table + ' WHERE id IN (' + ','.join(['%s'] * len(ids)) + ')'
            values = await asyncio.to_thread(self._query, self.product, sql, tuple(ids))
            return {row['id']: row['name'] for row in values}
        company_ids = {row['company_id'] for row in rows if row['company_id'] is not None}
        product_ids = {row['product_id'] for row in rows if row['product_id'] is not None}
        companies, products = await asyncio.gather(names('company', company_ids), names('product', product_ids))
        result = []
        for row in rows:
            item = public_row(row)
            item['companyName'] = companies.get(row['company_id'])
            item['productName'] = products.get(row['product_id'])
            result.append(item)
        return result

    async def p2_report(self, company_id=None, product_id=None):
        conditions, args = [], []
        if company_id is not None: conditions.append('p.company_id=%s'); args.append(company_id)
        if product_id is not None: conditions.append('p.id=%s'); args.append(product_id)
        sql = 'SELECT p.id,p.company_id,c.name AS company_name FROM product p JOIN company c ON c.id=p.company_id'
        if conditions: sql += ' WHERE ' + ' AND '.join(conditions)
        products = await asyncio.to_thread(self._query, self.product, sql, tuple(args))
        totals = {'products': len(products), 'documents': 0, 'links': 0, 'failures': 0}
        if not products: return {'companies': [], 'totals': totals}
        product_ids = tuple(row['id'] for row in products)
        company_ids = tuple({row['company_id'] for row in products})
        pmarks = ','.join(['%s'] * len(product_ids))
        cmarks = ','.join(['%s'] * len(company_ids))
        docs, statuses, failures = await asyncio.gather(
            asyncio.to_thread(self._query, self.product, "SELECT id,product_id,type FROM document WHERE link_status='current' AND product_id IN (" + pmarks + ')', product_ids),
            asyncio.to_thread(self._query, self.crawl, 'SELECT product_id,type,status FROM product_document_status WHERE product_id IN (' + pmarks + ')', product_ids),
            asyncio.to_thread(self._query, self.crawl, 'SELECT company_id,product_id,reason FROM document_failure WHERE company_id IN (' + cmarks + ')' + (' AND product_id=%s' if product_id is not None else ''), company_ids + ((product_id,) if product_id is not None else ())),
        )
        linked = {(row['product_id'], row['type']) for row in docs}
        status_map = {(row['product_id'], row['type']): row['status'] for row in statuses
                      if row['status'] != 'downloaded'}
        reports = []
        for cid in sorted(company_ids):
            own = [row for row in products if row['company_id'] == cid]
            ids = {row['id'] for row in own}
            own_docs = [row for row in docs if row['product_id'] in ids]
            own_failures = [row for row in failures if row['company_id'] == cid]
            failure_counts = {}
            for failure in own_failures:
                reason = failure['reason']
                failure_counts[reason] = failure_counts.get(reason, 0) + 1
            materials = {}
            for kind in ('clause', 'rate_table', 'cash_value_table', 'prospectus'):
                counts = {}
                for pid in ids:
                    key = (pid, kind)
                    state = 'downloaded' if key in linked else status_map.get(key, 'not_run')
                    counts[state] = counts.get(state, 0) + 1
                materials[kind] = counts
            reports.append({'companyId': cid, 'companyName': own[0]['company_name'], 'products': len(own), 'documents': len({row['id'] for row in own_docs}), 'links': len(own_docs), 'failures': failure_counts, 'materials': materials})
        totals.update({'documents': len({row['id'] for row in docs}), 'links': len(docs), 'failures': len(failures)})
        return {'companies': reports, 'totals': totals}
