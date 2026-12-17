"""Prepare a formula task's verified source and layout scope."""

import asyncio
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .association_detail import ATTACHMENT_TYPES, normalize_filing_number
from .association_layouts import (
    AttachmentError, AttachmentPage, PREFIX as ASSOCIATION_PREFIX, READABLE, RetainedAttachment,
    _put_verified_object, _read_verified_object,
)
from .company_adapter import normalize_text
from .documents import (
    LAYOUT_TYPES, NUMERIC_LAYOUT_TYPES, DocumentNotFoundError, LayoutStorageError,
    NumericLayoutError, SavedLayoutNotFoundError, TextLayoutError, UnsupportedLayoutDocumentError, _layout_status,
)
from .numeric_pdf.common import stable_hash
from .numeric_pdf.models import ParseConfig
from .agent_runtime.numeric_table_model import require_numeric_v2
from .products import ProductNotFoundError, _company_conflict


EVIDENCE_PREFIX = 'formula-layouts/v1/'
NUMERIC_ARTIFACT_LAYOUT_PREFIX = 'numeric-table-layouts/v1/'
IDENTIFIER = re.compile(r'[A-Za-z0-9_.-]{1,128}')
DIGEST = re.compile(r'[a-f0-9]{64}')


class FormulaInputError(ValueError):
    pass


def _valid_identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) and value not in ('.', '..')


def _coverage(layout, expected_pages):
    pages = {page.get('page', page.get('page_number')): page for page in layout['pages']} if layout else {}
    if len(pages) != (len(layout['pages']) if layout else 0) or any(
        type(number) is not int or not 1 <= number <= expected_pages for number in pages
    ):
        raise FormulaInputError('layout_page_count_mismatch')
    readable = [number for number, page in sorted(pages.items()) if page.get('status', 'completed') in READABLE]
    missing = sorted(set(range(1, expected_pages + 1)) - pages.keys())
    unreadable = sorted(pages.keys() - set(readable))
    return {
        'expected_pages': expected_pages, 'readable_pages': readable,
        'missing_pages': missing, 'unreadable_pages': unreadable,
        'status': ('failed' if not readable else 'partial' if missing or unreadable else _layout_status(layout)),
    }


class FormulaInputService:
    """Use current catalog assignments and freeze the exact layouts supplied to formula extraction.

    prepare() accepts an exact association termsno, optional current document IDs,
    and optionally a path to a trusted retained bundle manifest. It returns JSON
    data with formal documents and separate review-only retained attachments.
    Only the existing layout cache and object evidence can be written.
    """

    def __init__(self, documents):
        self.documents = documents

    async def _index(self, termsno):
        sql = """
            SELECT r.id AS index_record_id, p.id AS product_id, r.company_id, c.name AS company_name,
                   r.name, r.filing_number, r.detail_evidence, r.source_url
            FROM product_index_record r
            JOIN product p ON p.id=r.product_id AND p.company_id=r.company_id
                AND p.association_record_id=r.association_record_id
            JOIN company c ON c.id=r.company_id
            WHERE r.source_key=%s AND r.association_record_id=%s
                AND NOT EXISTS (
                    SELECT 1 FROM product_index_record peer
                    WHERE peer.product_id=p.id AND peer.id<>r.id AND peer.association_record_id IS NOT NULL
                )
        """
        rows = await asyncio.to_thread(self.documents._query, self.documents.product, sql,
                                       ('association:' + termsno, termsno))
        if len(rows) != 1:
            raise FormulaInputError('association_record_unverified')
        return rows[0]

    def _select_documents(self, rows, document_ids):
        if document_ids is None:
            return rows
        by_id = {row['id']: row for row in rows}
        if not by_id.keys() >= set(document_ids):
            raise FormulaInputError('document_outside_formula_scope')
        return [by_id[document_id] for document_id in document_ids]

    async def prepare(self, termsno, *, document_ids=None, retained_manifest=None,
                      numeric_repository=None, numeric_artifact_ids=()):
        if not _valid_identifier(termsno):
            raise FormulaInputError('invalid_association_record')
        if document_ids is not None:
            document_ids = tuple(document_ids)
            if any(type(document_id) is not int or document_id < 1 for document_id in document_ids):
                raise FormulaInputError('invalid_document_id')
            document_ids = tuple(dict.fromkeys(document_ids))

        index = await self._index(termsno)
        product_id = index['product_id']
        available = await self.documents._current_layout_documents(product_id)
        rows = self._select_documents(available, document_ids)
        retained = {}
        if retained_manifest is not None:
            retained = await self._prepare_retained(termsno, index, Path(retained_manifest))
        published = await self._registered_numeric(product_id, rows, numeric_repository, numeric_artifact_ids)
        by_document = {item['source']['document_id']: item for item in published.values()}
        documents = [self._prepare_numeric_document(row, by_document[row['id']]) if row['id'] in by_document
                     else await self._prepare_document(product_id, row) for row in rows]
        try:
            latest_index = await self._index(termsno)
            latest_available = await self.documents._current_layout_documents(product_id)
            latest_rows = self._select_documents(latest_available, document_ids)
        except (FormulaInputError, ProductNotFoundError) as error:
            raise FormulaInputError('formula_source_changed') from error
        if index != latest_index or rows != latest_rows:
            raise FormulaInputError('formula_source_changed')
        return {
            'termsno': termsno, 'product_id': product_id, 'index_record_id': index['index_record_id'],
            'company_id': index['company_id'], 'company_name': index['company_name'], 'product_name': index['name'],
            'filing_number': index['filing_number'], 'index_source_url': index['source_url'],
            'documents': documents, 'retained_attachments': [], 'published_numeric': published, **retained,
            'missing_document_types': [
                kind for kind in LAYOUT_TYPES if not any(row['type'] == kind for row in latest_available)
            ],
        }

    async def _registered_numeric(self, product_id, rows, repository, artifact_ids):
        if artifact_ids and repository is None:
            raise FormulaInputError('numeric_artifact_repository_required')
        documents = {row['id']: row for row in rows}
        artifacts, selected = {}, {}
        for artifact_id in dict.fromkeys(artifact_ids):
            if type(artifact_id) is not int or artifact_id < 1:
                raise FormulaInputError('invalid_numeric_artifact_id')
            artifact = await repository.read(product_id, artifact_id, include_layout=True)
            if artifact is None:
                raise FormulaInputError('numeric_artifact_not_found')
            source, layout, result = artifact['source'], artifact['layout'], artifact['result']
            require_numeric_v2(result)
            row = documents.get(source['document_id'])
            version = stable_hash(['document-version-v1', str(source['document_id']), source['source_sha256']])
            if (source['product_id'] != product_id or row is None or row['type'] not in NUMERIC_LAYOUT_TYPES
                    or source['source_sha256'] != row['sha256'] or source['layout_version'] != 'mapping-input-v1'
                    or layout['document_version_id'] != version or result['document_version_id'] != version
                    or layout['document_type'] != LAYOUT_TYPES[row['type']]
                    or result['document_type'] != LAYOUT_TYPES[row['type']]):
                raise FormulaInputError('numeric_artifact_snapshot_mismatch')
            identity = source['layout_sha256'], source['layout_revision_id']
            if selected.setdefault(row['id'], identity) != identity:
                raise FormulaInputError('numeric_artifact_layout_conflict')
            artifacts[artifact_id] = artifact
        return artifacts

    @staticmethod
    def _prepare_numeric_document(row, artifact):
        source, layout = artifact['source'], artifact['layout']
        return dict(document_id=row['id'], type=row['type'], source_sha256=row['sha256'],
                    source_pdf_key=row['storage_key'], source_kind='product_document',
                    original_verified=True, original_verification='numeric_registration',
                    layout=layout, layout_schema=source['layout_version'],
                    document_version_id=layout['document_version_id'], layout_key=source['layout_key'],
                    layout_sha256=source['layout_sha256'],
                    coverage=_coverage(layout, max((page.get('page', page.get('page_number'))
                                                    for page in layout['pages']), default=0)))

    async def _prepare_document(self, product_id, row):
        document_id, kind, digest = row['id'], row['type'], row['sha256']
        item = {'document_id': document_id, 'type': kind, 'source_sha256': digest,
                'source_pdf_key': row['storage_key'], 'source_kind': 'product_document',
                'original_verified': False, 'layout': None}
        expected_pages = 0
        try:
            original = await _read_verified_object(self.documents, row['storage_key'], digest, 'source_pdf')
            item['original_verified'] = True
            expected_pages = await asyncio.to_thread(lambda: len(PdfReader(BytesIO(original)).pages))
            try:
                body = await self.documents.get_saved_layout(document_id)
            except SavedLayoutNotFoundError:
                body = await self.documents.parse_document(document_id)
            layout = await asyncio.to_thread(json.loads, body)
            schema = 'mapping-input-v1' if kind in NUMERIC_LAYOUT_TYPES else 'document-content-v1'
            version = stable_hash(['document-version-v1', str(document_id), digest])
            if (not isinstance(layout, dict) or layout.get('schema') != schema
                    or layout.get('source_sha256') != digest or layout.get('document_type') != LAYOUT_TYPES[kind]
                    or layout.get('document_version_id') != version):
                raise FormulaInputError('layout_source_mismatch')
            coverage = _coverage(layout, expected_pages)
            layout_sha256 = sha256(body).hexdigest()
            key = f'{EVIDENCE_PREFIX}{product_id}/{document_id}/{digest}/{layout_sha256}.json'
            await _put_verified_object(self.documents, key, body, layout_sha256, 'layout')
        except LayoutStorageError:
            reason = 'storage_error'
        except (PyPdfError, UnicodeError, json.JSONDecodeError, KeyError, TypeError):
            reason = 'invalid_pdf_or_layout'
        except (AttachmentError, FormulaInputError, NumericLayoutError, TextLayoutError) as error:
            reason = str(error)
        except (DocumentNotFoundError, UnsupportedLayoutDocumentError):
            reason = 'document_version_unavailable'
        else:
            item.update(layout=layout, layout_schema=schema, document_version_id=version, layout_key=key,
                        layout_sha256=layout_sha256, coverage=coverage)
            return item
        item.update(coverage=_coverage(None, expected_pages), reason=reason)
        return item

    async def read_layout(self, layout_key, layout_sha256):
        """Read layout JSON after verifying the persisted bytes against the handoff digest."""
        if (not isinstance(layout_sha256, str) or not DIGEST.fullmatch(layout_sha256)
                or not isinstance(layout_key, str) or not layout_key.startswith((EVIDENCE_PREFIX, ASSOCIATION_PREFIX, NUMERIC_ARTIFACT_LAYOUT_PREFIX))
                or layout_key.rsplit('/', 1)[-1] != f'{layout_sha256}.json'
                or any(part in ('', '.', '..') for part in layout_key.split('/'))):
            raise FormulaInputError('invalid_formula_layout_reference')
        body = await _read_verified_object(self.documents, layout_key, layout_sha256, 'layout')
        return await asyncio.to_thread(json.loads, body)

    async def _prepare_retained(self, termsno, index, path):
        try:
            body = await asyncio.to_thread(path.read_bytes)
            manifest = json.loads(body)
        except (OSError, ValueError) as error:
            raise FormulaInputError('invalid_retained_manifest') from error
        if not isinstance(manifest, dict) or not isinstance(manifest.get('attachments'), list):
            raise FormulaInputError('invalid_retained_manifest')
        if manifest.get('termsno') != termsno:
            raise FormulaInputError('retained_record_mismatch')
        detail = json.loads(index['detail_evidence']) if index['detail_evidence'] else {}
        product = manifest.get('product')
        company_name = index['company_name']
        if (not isinstance(product, dict)
                or not isinstance(product.get('公司名称'), str)
                or normalize_text(product['公司名称']) != normalize_text(company_name)
                or any(_company_conflict(evidence, company_name) for evidence in (
                    detail.get('company') or {}, (detail.get('latestAttempt') or {}).get('company') or {},
                ))):
            raise FormulaInputError('retained_company_mismatch')
        filing = detail.get('filing') or {}
        expected_codes = {normalize_filing_number(raw)
                          for raw in (index['filing_number'], filing.get('normalized'))} - {None}
        provided_code = normalize_filing_number(product.get('产品条款文字编码'))
        if (filing.get('status') in ('conflict', 'unreliable', 'company_conflict')
                or expected_codes and expected_codes != {provided_code}):
            raise FormulaInputError('retained_filing_mismatch')

        attachments = []
        seen = set()
        for entry in manifest['attachments']:
            if not isinstance(entry, dict):
                raise FormulaInputError('invalid_retained_attachment')
            code, file_id = entry.get('type'), entry.get('fileId')
            if not isinstance(code, str) or code not in ATTACHMENT_TYPES or not _valid_identifier(file_id):
                raise FormulaInputError('invalid_retained_attachment')
            if (code, file_id) in seen:
                raise FormulaInputError('duplicate_retained_attachment')
            seen.add((code, file_id))
            kind = ATTACHMENT_TYPES[code]
            known = ((detail.get('disclosures') or {}).get(kind) or {}).get('attachments') or []
            if known and not any(attachment.get('attachment_id') == file_id for attachment in known):
                raise FormulaInputError('retained_attachment_mismatch')
            expected, fetched = entry.get('totalPages'), entry.get('fetchedPages')
            if (type(expected) is not int or type(fetched) is not int
                    or not 1 <= expected <= ParseConfig.max_pages or not 0 <= fetched <= expected):
                raise FormulaInputError('invalid_retained_page_count')
            attachments.append((entry, kind))

        receipts = [await self._prepare_retained_attachment(termsno, path.parent, entry, kind)
                    for entry, kind in attachments]
        return {'retained_attachments': receipts, 'retained_manifest_sha256': sha256(body).hexdigest()}

    async def _retained_file(self, root, key):
        try:
            return await asyncio.to_thread((root / key).read_bytes)
        except FileNotFoundError:
            obj = await self.documents._storage_call(self.documents.storage.get_if_present, key)
            return obj['body'] if obj is not None else None

    async def _retained_pdf(self, root, entry):
        key, digest = entry.get('pdfKey'), entry.get('pdfSha256')
        if key is None and digest is None:
            return None
        if not isinstance(digest, str) or not DIGEST.fullmatch(digest) or key != f'documents/{digest}.pdf':
            raise FormulaInputError('invalid_retained_pdf_reference')
        body = await self._retained_file(root, key)
        if body is None:
            return {'storage_key': key, 'sha256': digest, 'status': 'unavailable'}
        if sha256(body).hexdigest() != digest:
            raise FormulaInputError('retained_pdf_hash_mismatch')
        page_count = await asyncio.to_thread(lambda: len(PdfReader(BytesIO(body)).pages))
        if page_count != entry['fetchedPages']:
            raise FormulaInputError('retained_pdf_page_count_mismatch')
        await _put_verified_object(self.documents, key, body, digest, 'source_pdf', 'application/pdf')
        return {'storage_key': key, 'sha256': digest, 'page_count': page_count, 'status': 'verified'}

    async def _prepare_retained_attachment(self, termsno, root, entry, kind):
        file_id, expected = entry['fileId'], entry['totalPages']
        directory = f"{entry['type']}-{file_id.split('_', 1)[0]}"
        item = {'document_id': None, 'attachment_id': file_id, 'type': kind, 'layout': None,
                'source_kind': 'association_page_images', 'original_pages': [], 'retained_pdf': None}
        pages, processed = [], []
        status = 'failed'
        try:
            # The retained PDF is a bundle artefact. The source page images are the OCR input,
            # including when the bundle's PDF re-encoded those images or is unavailable.
            item['retained_pdf'] = await self._retained_pdf(root, entry)
            for number in range(1, entry['fetchedPages'] + 1):
                local_key = f'{directory}/p{number:03d}.png'
                try:
                    image = await asyncio.to_thread((root / local_key).read_bytes)
                except FileNotFoundError:
                    image = await self._retained_file(root, f'association/{termsno}/{local_key}')
                if image is not None:
                    pages.append(AttachmentPage(number, sha256(image).hexdigest(), image))
            attachment = RetainedAttachment(termsno, file_id, kind, expected, tuple(pages))
            receipt, = await self.documents.parse_association_attachments([attachment])
            status = receipt['status']
            processed = receipt.get('processed_pages', [])
            item.update({key: receipt[key] for key in ('reason', 'evidence_key', 'source_pdf_key', 'source_sha256',
                                                       'layout_key', 'layout_sha256') if key in receipt})
            if 'evidence_key' in receipt:
                readback = await self.documents.get_association_layout(receipt['evidence_key'])
                layout = readback['layout']
                item['original_pages'] = readback['evidence']['pages']
                if layout is not None:
                    item.update(layout=layout, layout_schema=layout['schema'],
                                document_version_id=layout['document_version_id'])
        except (LayoutStorageError, SavedLayoutNotFoundError):
            item['reason'] = 'storage_error'
        except (OSError, PyPdfError):
            item['reason'] = 'invalid_retained_file'
        except (FormulaInputError, AttachmentError) as error:
            item['reason'] = str(error)
        else:
            retained = {page.number for page in pages}
            item['coverage'] = {
                'expected_pages': expected, 'readable_pages': processed, 'status': status,
                'missing_pages': sorted(set(range(1, expected + 1)) - retained),
                'unreadable_pages': sorted(retained - set(processed)),
            }
            return item
        item['coverage'] = _coverage(None, expected)
        return item
