"""Persist layouts and page evidence for already retained association attachments."""
import asyncio
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import re

from PIL import Image
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .documents import (
    DocumentNotFoundError, LAYOUT_TYPES, LayoutStorageError, NUMERIC_LAYOUT_TYPES,
    NumericLayoutError, SavedLayoutNotFoundError, TextLayoutError,
    _layout_key, _layout_status, _parse_numeric_layout, _parse_text_layout, logger,
)
from .numeric_pdf.common import stable_hash
from .numeric_pdf.image_pdf import image_pdf
from .numeric_pdf.models import ParseConfig


PREFIX = 'association-layouts/v1/'
EVIDENCE_SCHEMA = 'association-layout-evidence-v1'
READABLE = {'completed', 'completed_with_warnings'}


@dataclass(frozen=True)
class AttachmentPage:
    number: int
    sha256: str
    image: bytes


@dataclass(frozen=True)
class RetainedAttachment:
    termsno: str
    attachment_id: str
    type: str
    expected_pages: int
    pages: tuple[AttachmentPage, ...]
    document_id: int | None = None
    pdf_sha256: str | None = None
    pdf_storage_key: str | None = None


class AttachmentError(ValueError):
    pass


def _digest(body):
    return sha256(body).hexdigest()


def _json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _read_images(attachment):
    for part in (attachment.termsno, attachment.attachment_id):
        if not isinstance(part, str) or not re.fullmatch(r'[A-Za-z0-9_.-]+', part) or part in ('.', '..'):
            raise AttachmentError('invalid_source_identifier')
    if attachment.type not in LAYOUT_TYPES:
        raise AttachmentError('unsupported_attachment_type')
    if type(attachment.expected_pages) is not int or not 1 <= attachment.expected_pages <= ParseConfig.max_pages:
        raise AttachmentError('invalid_expected_pages')
    previous = 0
    images, pages = {}, []
    for page in attachment.pages:
        if type(page.number) is not int or not previous < page.number <= attachment.expected_pages:
            raise AttachmentError('invalid_page_order')
        previous = page.number
        if _digest(page.image) != page.sha256:
            raise AttachmentError('image_hash_mismatch')
        try:
            with Image.open(BytesIO(page.image), formats=['PNG', 'JPEG']) as source:
                images[page.number] = source.convert('RGB')
                pages.append({
                    'source_page': page.number, 'sha256': page.sha256, 'image_size': list(source.size),
                    'content_type': Image.MIME[source.format],
                })
        except (OSError, Image.DecompressionBombError) as error:
            raise AttachmentError('invalid_page_image') from error
    return images, pages


def _check_image_pdf(body, images):
    if list(images) != list(range(1, len(images) + 1)):
        raise AttachmentError('pdf_requires_contiguous_page_prefix')
    try:
        reader = PdfReader(BytesIO(body))
        if len(reader.pages) != len(images):
            raise AttachmentError('pdf_page_count_mismatch')
        for page, expected in zip(reader.pages, images.values(), strict=True):
            _check_pdf_page(page, expected)
    except (PyPdfError, OSError) as error:
        raise AttachmentError('invalid_source_pdf') from error


def _check_pdf_page(page, expected):
    placements = []

    def visit(operator, _operands, matrix, _text_matrix):
        if operator == b'Do':
            placements.append(tuple(matrix))

    contents = page.get_contents()
    if (contents is None or page.rotation or page.cropbox != page.mediabox or len(page.images) != 1
            or any(operator not in (b'q', b'Q', b'cm', b'Do') for _, operator in contents.operations)):
        raise AttachmentError('pdf_page_image_mismatch')
    page.extract_text(visitor_operand_before=visit)
    box = page.mediabox
    expected_matrix = (box.width, 0, 0, box.height, box.left, box.bottom)
    if len(placements) != 1 or any(abs(actual - wanted) > 0.01 for actual, wanted in zip(
            placements[0], expected_matrix, strict=True)):
        raise AttachmentError('pdf_page_image_mismatch')
    actual = page.images[0].image.convert('RGB')
    if actual.size != expected.size or actual.tobytes() != expected.tobytes():
        raise AttachmentError('pdf_page_image_mismatch')


async def _bound_pdf(service, attachment, images):
    key = attachment.pdf_storage_key
    if attachment.document_id is not None:
        row = await service._layout_document(attachment.document_id)
        if (row['type'] != attachment.type or row['mime_type'] != 'application/pdf'
                or row['sha256'] != attachment.pdf_sha256 or key not in (None, row['storage_key'])):
            raise AttachmentError('document_source_mismatch')
        key = row['storage_key']
    else:
        row = None
    if key is None and attachment.pdf_sha256 is None:
        return None, None, None
    if not key or not attachment.pdf_sha256:
        raise AttachmentError('pdf_binding_required')
    body = await _read_verified_object(service, key, attachment.pdf_sha256, 'source_pdf')
    await asyncio.to_thread(_check_image_pdf, body, images)
    return body, key, row


def _describe_layout(layout, evidence, pages):
    reported = {p.get('page', p.get('page_number')): p for p in layout['pages']}
    if len(reported) != len(layout['pages']) or list(reported) != list(range(1, pages[-1]['source_page'] + 1)):
        raise AttachmentError('layout_page_count_mismatch')
    processed, page_errors = [], []
    for entry in pages:
        number = entry['source_page']
        page = reported[number]
        status = page.get('status', 'completed')
        reasons = page.get('review_reasons', [])
        entry.update(layout_page=number, layout_size=[page.get('width'), page.get('height')],
                     status=status, review_reasons=reasons)
        if status in READABLE:
            processed.append(number)
        else:
            ocr = page.get('ocr', {})
            if ocr:
                entry['ocr'] = ocr
            reason = ocr.get('error') or page.get('error') or next(iter(reasons), status)
            page_errors.append({'source_page': number, 'reason': reason})
    parse_status = _layout_status(layout)
    status = ('failed' if not processed or parse_status == 'failed' else
              'partial' if evidence['missing_pages'] or page_errors else parse_status)
    evidence.update(status=status, layout_status=parse_status, processed_pages=processed, page_errors=page_errors,
                    covered_pages=len(processed),
                    attempted_pages=[page['source_page'] for page in pages],
                    review_required=status != 'completed' or bool(layout.get('review_reasons')))
    if page_errors:
        evidence['reason'] = page_errors[0]['reason']
    elif evidence['missing_pages']:
        evidence['reason'] = 'missing_pages'


async def _put(service, key, body, content_type='application/json'):
    try:
        return await service._storage_call(service.storage.put_if_absent, key, body, content_type)
    except LayoutStorageError as error:
        error.object_key = key
        raise


async def _read_verified_object(service, key, digest, kind):
    if not await service._storage_call(service.storage.exists, key):
        raise AttachmentError(f'{kind}_missing')
    body = await service._read_saved_layout(key)
    if _digest(body) != digest:
        raise AttachmentError(f'{kind}_hash_mismatch')
    return body


async def _put_verified_object(service, key, body, digest, kind, content_type='application/json'):
    if not await _put(service, key, body, content_type):
        await _read_verified_object(service, key, digest, kind)


async def _confirm_publication(service, evidence, layout_body, publish=False):
    # Older evidence used saved_layout_key directly. Newly written evidence records the target
    # until the formal object is confirmed, including when a retry resumes an interrupted write.
    key = evidence.pop('publication_target', None) or evidence.get('saved_layout_key')
    if not key:
        return False
    if key != _layout_key({'id': evidence['document_id'], 'type': evidence['type'],
                           'sha256': evidence['source_sha256']}) or layout_body is None:
        raise AttachmentError('invalid_evidence_saved_layout_key')
    created = False
    if not await service._storage_call(service.storage.exists, key):
        if not publish:
            raise SavedLayoutNotFoundError(key)
        created = await _put(service, key, layout_body)
    if not created and _digest(await service._read_saved_layout(key)) != evidence['layout_sha256']:
        raise AttachmentError('existing_saved_layout_conflict')
    evidence['saved_layout_key'] = key
    return created


async def _existing_layout(service, key, row, pages, evidence):
    body = await service._read_saved_layout(key)
    try:
        layout = json.loads(body)
        numeric = row['type'] in NUMERIC_LAYOUT_TYPES
        if (layout.get('source_sha256') != row['sha256']
                or layout.get('document_type') != LAYOUT_TYPES[row['type']]
                or layout.get('schema') != ('mapping-input-v1' if numeric else 'document-content-v1')
                or layout.get('document_version_id') != stable_hash(['document-version-v1', str(row['id']), row['sha256']])):
            raise AttachmentError('existing_saved_layout_conflict')
        _describe_layout(layout, evidence, pages)
    except (TypeError, KeyError, ValueError) as error:
        raise AttachmentError('existing_saved_layout_conflict') from error
    if evidence['status'] not in READABLE:
        raise AttachmentError('existing_saved_layout_conflict')
    return body


async def _process(service, attachment, receipt):
    images, pages = await asyncio.to_thread(_read_images, attachment)
    missing = [number for number in range(1, attachment.expected_pages + 1) if number not in images]
    receipt.update(expected_pages=attachment.expected_pages, missing_pages=missing, processed_pages=[],
                   attempted_pages=[], covered_pages=0, status='failed')
    if not images:
        raise AttachmentError('missing_pages')
    body, pdf_key, row = await _bound_pdf(service, attachment, images)
    version = stable_hash([attachment.type, attachment.expected_pages,
                           [[page.number, page.sha256] for page in attachment.pages]])
    base = f'{PREFIX}{attachment.termsno}/{attachment.attachment_id}/{version}'
    scope = f'{base}/documents/{row["id"]}/{row["sha256"]}' if row else base
    reuse_key = f'{scope}/{"review-evidence" if missing else "evidence"}.json'
    saved_key = _layout_key(row) if row and not missing else None
    evidence = {
        'schema': EVIDENCE_SCHEMA, **receipt, 'source_version': version, 'pages': pages,
        'coordinate_space': 'top-left PDF points; scale by image_size / layout_size',
        'review_required': True,
    }
    async with service._layout_lock(saved_key or reuse_key):
        exists = service.storage.exists
        if await service._storage_call(exists, reuse_key):
            stored, layout_body, _ = await _read_evidence(service, reuse_key)
            _copy_progress(receipt, stored)
            receipt.update({key: stored[key] for key in
                            ('source_sha256', 'source_pdf_key', 'layout_sha256', 'layout_key') if key in stored})
            published = await _confirm_publication(service, stored, layout_body, publish=True)
            return _receipt(stored, reuse_key, 'saved' if published else 'reused')
        if body is None:
            body = await asyncio.to_thread(image_pdf, (images.get(n) for n in range(1, max(images) + 1)))
            digest = _digest(body)
            pdf_key = f'{base}/sources/{digest}.pdf'
            await _put_verified_object(service, pdf_key, body, digest, 'source_pdf', 'application/pdf')
        else:
            digest = attachment.pdf_sha256
        evidence.update(source_sha256=digest, source_pdf_key=pdf_key)
        receipt.update(source_sha256=digest, source_pdf_key=pdf_key)
        for entry, page in zip(pages, attachment.pages, strict=True):
            key = f'{base}/pages/{page.number}-{page.sha256}'
            await _put_verified_object(service, key, page.image, page.sha256, 'source_image', entry['content_type'])
            entry['image_key'] = key

        if saved_key and await service._storage_call(exists, saved_key):
            layout_body = await _existing_layout(service, saved_key, row, pages, evidence)
        else:
            parser = _parse_numeric_layout if attachment.type in NUMERIC_LAYOUT_TYPES else _parse_text_layout
            identity = row['id'] if row else stable_hash([attachment.termsno, attachment.attachment_id, version])
            try:
                layout = await asyncio.to_thread(parser, body, identity, LAYOUT_TYPES[attachment.type], digest)
                _describe_layout(layout, evidence, pages)
                layout_body = _json_bytes(layout) if evidence['status'] != 'failed' else None
            except (NumericLayoutError, TextLayoutError) as error:
                evidence.update(status='failed', reason=str(error),
                                attempted_pages=[page['source_page'] for page in pages])
                layout_body = None
        _copy_progress(receipt, evidence)
        if saved_key and evidence['status'] in READABLE:
            evidence['publication_target'] = saved_key
        if layout_body is not None:
            layout_digest = _digest(layout_body)
            layout_key = f'{scope}/layouts/{layout_digest}.json'
            await _put_verified_object(service, layout_key, layout_body, layout_digest, 'layout')
            evidence.update(layout_key=layout_key, layout_sha256=layout_digest)
            receipt.update(layout_key=layout_key, layout_sha256=layout_digest)
        evidence_body = _json_bytes(evidence)
        all_retained_read = evidence['covered_pages'] == len(pages) and evidence['status'] != 'failed'
        key = reuse_key if all_retained_read else f'{scope}/review/{_digest(evidence_body)}.json'
        created = await _put(service, key, evidence_body)
        if not created:
            evidence, layout_body, _ = await _read_evidence(service, key)
        published = await _confirm_publication(service, evidence, layout_body, publish=True)
        state = 'failed' if evidence['status'] == 'failed' else 'saved' if created or published else 'reused'
        return _receipt(evidence, key, state)


def _receipt(evidence, key, state):
    return {**{name: value for name, value in evidence.items()
               if name not in ('schema', 'pages', 'coordinate_space')},
            'state': state, 'evidence_key': key}


def _copy_progress(receipt, evidence):
    receipt.update(processed_pages=evidence['processed_pages'], attempted_pages=evidence['attempted_pages'],
                   covered_pages=evidence['covered_pages'], layout_status=evidence.get('layout_status'))


async def parse_attachments(service, attachments):
    receipts = []
    for attachment in attachments:
        receipt = {'termsno': attachment.termsno, 'attachment_id': attachment.attachment_id,
                   'type': attachment.type, 'document_id': attachment.document_id}
        try:
            receipt = await _process(service, attachment, receipt)
        except (AttachmentError, DocumentNotFoundError, LayoutStorageError) as error:
            reason = ('storage_error' if isinstance(error, LayoutStorageError) else
                      'document_not_found' if isinstance(error, DocumentNotFoundError) else str(error))
            receipt.update(state='failed', status='failed', reason=reason, review_required=True)
            if isinstance(error, LayoutStorageError) and hasattr(error, 'object_key'):
                receipt['failed_object_key'] = error.object_key
        receipts.append(receipt)
    return receipts


async def _read_evidence(service, evidence_key):
    if not evidence_key.startswith(PREFIX) or not evidence_key.endswith('.json'):
        raise AttachmentError('invalid_evidence_key')
    if not await service._storage_call(service.storage.exists, evidence_key):
        raise SavedLayoutNotFoundError(evidence_key)
    raw = await service._read_saved_layout(evidence_key)
    try:
        evidence = json.loads(raw)
    except (ValueError, UnicodeError) as error:
        raise AttachmentError('invalid_evidence_json') from error
    scope, _, name = evidence_key.rpartition('/')
    if scope.endswith('/review'):
        if name != f'{_digest(raw)}.json':
            raise AttachmentError('evidence_hash_mismatch')
        scope = scope.removesuffix('/review')
    elif name not in ('evidence.json', 'review-evidence.json'):
        raise AttachmentError('invalid_evidence_key')
    if not isinstance(evidence, dict) or evidence.get('schema') != EVIDENCE_SCHEMA:
        raise AttachmentError('invalid_evidence_schema')
    layout = body = None
    if key := evidence.get('layout_key'):
        digest = evidence['layout_sha256']
        if key != f'{scope}/layouts/{digest}.json':
            raise AttachmentError('invalid_evidence_layout_key')
        body = await _read_verified_object(service, key, digest, 'layout')
        layout = json.loads(body)
        if layout.get('source_sha256') != evidence.get('source_sha256'):
            raise AttachmentError('layout_source_mismatch')
    await _read_verified_object(service, evidence['source_pdf_key'], evidence['source_sha256'], 'source_pdf')
    for page in evidence['pages']:
        await _read_verified_object(service, page['image_key'], page['sha256'], 'source_image')
    return evidence, body, layout


async def read_layout(service, evidence_key):
    evidence, body, layout = await _read_evidence(service, evidence_key)
    await _confirm_publication(service, evidence, body)
    return {'evidence': evidence, 'layout': layout}
