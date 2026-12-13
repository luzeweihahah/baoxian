"""Material evidence for a resolved product and its linked document versions."""

from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field

from .documents import DocumentNotFoundError, LayoutStorageError, TEXT_LAYOUT_TYPES, SavedLayoutNotFoundError
from .published_materials import read_text


class ProductDocumentRead(BaseModel):
    model_config = ConfigDict(extra='forbid')

    document_id: int = Field(gt=0, strict=True)
    page: int | None = Field(default=None, gt=0, strict=True)
    section: str | None = Field(default=None, min_length=1, max_length=256)
    offset: int = Field(default=0, ge=0, strict=True)


def document_reference(source):
    document_id = source['documentId']
    snapshot_id = source.get('id') or None
    return {
        'document_id': document_id, 'type': source['type'], 'version_status': source['linkStatus'],
        'snapshot_id': snapshot_id, 'source_url': source.get('sourceUrl') or source.get('downloadUrl'),
        'download_url': source.get('downloadUrl'), 'fetched_at': source.get('fetchedAt'),
        'file_url': f'/api/documents/{document_id}/file',
        'snapshot_url': f'/api/document-sources/{snapshot_id}/snapshot' if snapshot_id is not None else None,
    }


def material_diagnostics(product):
    records = []
    for record in product.get('associationRecords', []):
        evidence = record.get('detailEvidence') or {}
        detail, filing = evidence.get('detail', {}), evidence.get('filing', {})
        attempt = evidence.get('latestAttempt', {})
        records.append({
            'association_record_id': record['associationRecordId'], 'filing_number': record.get('filingNumber'),
            'source_url': detail.get('source_url') or record.get('sourceUrl'),
            'detail_status': detail.get('status', 'unknown'), 'detail_reason': detail.get('reason'),
            'filing_status': filing.get('status', 'unknown'), 'filing_candidate': filing.get('raw'),
            'latest_attempt': {key: attempt[key] for key in ('status', 'reason', 'source_url', 'fetched_at') if key in attempt},
        })
    return {
        'product_id': product['id'], 'name': product.get('confirmedName') or product['name'],
        'company': product.get('companyName'), 'integration_status': product.get('integrationStatus'),
        'association_records': records, 'materials': product.get('materials', []),
        'current_documents': [document_reference(source) for source in product.get('sources', [])],
        'historical_documents': [document_reference(source) for source in product.get('history', [])],
    }


def _heading(section, file_url):
    return {**{field: section[field] for field in ('section_id', 'heading', 'clause_number', 'page_start', 'page_end')},
            'file_url': f"{file_url}#page={section['page_start']}"}


def _section_key(value):
    return normalize('NFKC', value or '').strip().casefold()


async def read_product_document(documents, product, request):
    source = next((item for sources in ('sources', 'history') for item in product.get(sources, [])
                   if item['documentId'] == request.document_id), None)
    if source is None:
        return {'code': 'document_outside_product', 'error': '该原件不属于当前产品。'}
    if source['type'] not in TEXT_LAYOUT_TYPES or source.get('mimeType') != 'application/pdf':
        return {'code': 'unsupported_text_document', 'error': '请选择正式条款或说明书 PDF。'}
    try:
        layout = await read_text(documents, product['id'], request.document_id)
    except (DocumentNotFoundError, SavedLayoutNotFoundError):
        return {'code': 'document_not_ready', 'error': '当前版本暂无已发布正文，请由外部 Codex 完成接入。'}
    except (ValueError, KeyError, TypeError):
        return {'code': 'document_storage_unavailable', 'error': '发布清单无效。'}
    except LayoutStorageError:
        return {'code': 'document_storage_unavailable', 'error': '暂时无法读取原件或解析结果。'}

    reference = document_reference(source)
    file_url = reference['file_url']
    result = {'product_id': product['id'], 'document': reference, 'document_version_id': layout['document_version_id'],
              'source_sha256': layout['source_sha256'], 'page_count': layout['page_count'],
              'layout_sha256': layout.get('layout_sha256'), 'parse_status': layout['status']}
    if request.page is not None:
        if request.page > layout['page_count']:
            return {**result, 'code': 'page_out_of_range', 'error': '页码超出 PDF 的物理页数。'}
        page = next((item for item in layout['pages'] if item['page_number'] == request.page), None)
        result['page'] = {'number': request.page, 'status': page['status'] if page else 'unavailable',
                          'review_reasons': page.get('review_reasons', []) if page else [],
                          'file_url': f'{file_url}#page={request.page}'}
    sections = layout['sections']
    key = _section_key(request.section)
    if request.section is not None and not key:
        return {**result, 'code': 'invalid_section', 'error': '请输入章节名称、编号或章节 ID。'}
    if key:
        exact = [item for item in sections if key in (_section_key(item['section_id']),
                 _section_key(item['clause_number']), _section_key(item['heading']))]
        matches = exact or [item for item in sections if key in _section_key(item['heading'])]
        if request.page is not None:
            matches = [item for item in matches if item['page_start'] <= request.page <= item['page_end']]
        if len(matches) != 1:
            return {**result, 'code': 'section_ambiguous' if matches else 'section_not_found',
                    'sections': [_heading(item, file_url) for item in matches[request.offset:request.offset + 20]],
                    'next_offset': request.offset + 20 if request.offset + 20 < len(matches) else None}
        section, = matches
        result['section'] = _heading(section, file_url)
        block_ids = set(section['block_ids'])
    else:
        block_ids = None
    if request.page is None and block_ids is None:
        return {**result, 'sections': [_heading(item, file_url) for item in sections[request.offset:request.offset + 20]],
                'next_offset': request.offset + 20 if request.offset + 20 < len(sections) else None}

    chunks = [item for item in layout['chunks'] if (request.page is None or item['page_number'] == request.page)
              and (block_ids is None or item.get('section_id') == section['section_id']
                   or block_ids.intersection(item['block_ids']))]
    items = chunks[request.offset:request.offset + 6]
    result['chunks'] = [
        {**{field: chunk[field] for field in ('kind', 'raw_text', 'page_number', 'source_spans', 'table_id') if field in chunk},
         'file_url': f"{file_url}#page={chunk['page_number']}"} for chunk in items
    ]
    result['next_offset'] = request.offset + 6 if request.offset + 6 < len(chunks) else None
    return result
