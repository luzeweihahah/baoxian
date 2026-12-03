"""Authenticated HTTP access to the bounded dividend sources and preview."""

import asyncio

from fastapi import Path, Query
from fastapi.responses import JSONResponse
from minio.error import MinioException
from urllib3.exceptions import HTTPError

from ..conversation_materials import document_reference
from ..documents import DocumentNotFoundError, LayoutStorageError, TextLayoutError, UnsupportedTextDocumentError
from ..insurance_service import product_identity
from .brochure import filing_key, read_brochure
from .notices import NOTICES, NoticeReader
from .preview import DividendRequest, READ_MODES, annotate_version, anniversary_for, estimate, history_for


async def get_illustration(documents, product, request):
    candidates = [source for source in product['sources'] if source['type'] == 'prospectus'
                  and source['linkStatus'] == 'current' and source['mimeType'] == 'application/pdf']
    if request.document_id is not None:
        candidates = [source for source in candidates if source['documentId'] == request.document_id]
    if not candidates:
        return {'status': 'brochure_missing' if request.document_id is None else 'brochure_outside_current_product'}
    if len(candidates) != 1:
        return {'status': 'brochure_ambiguous', 'candidates': [document_reference(x) for x in candidates]}
    source = candidates[0]
    document_id = source['documentId']
    try:
        parsed = await documents.get_parsed_content(document_id, prefer_saved=True)
        original = await documents.get_file(document_id)
    except (DocumentNotFoundError, UnsupportedTextDocumentError):
        return {'status': 'brochure_unavailable', 'source': document_reference(source)}
    except TextLayoutError as error:
        return {'status': 'brochure_parse_failed', 'reason': str(error), 'source': document_reference(source)}
    except (LayoutStorageError, MinioException, HTTPError, OSError):
        return {'status': 'brochure_storage_unavailable', 'source': document_reference(source)}
    return await asyncio.to_thread(read_brochure, original['body'], parsed, source, product['filingNumber'],
                                   request.case_id, request.method, request.conditions, request.policy_year)


def mount_dividends(app, products, documents, notices: NoticeReader):
    @app.get('/api/dividends/disclosures')
    async def disclosure_sources():
        return {'items': [{'key': n.key, 'url': n.url, 'company': n.company, 'period_kind': n.period}
                          for n in NOTICES.values()]}

    @app.get('/api/dividends/disclosures/{key}')
    async def disclosure(key: str, source_mode: READ_MODES = 'auto',
                         product_name: str | None = Query(default=None, min_length=1, max_length=200)):
        if key not in NOTICES:
            return JSONResponse(status_code=404, content={'code': 'disclosure_source_unknown'})
        result, failure = await notices.read(key, source_mode)
        if failure:
            return JSONResponse(status_code=503, content=failure)
        result['rows'] = [annotate_version(row) for row in result['rows']
                          if product_name is None or row['product_name'] == product_name]
        result['status'] = 'available' if result['rows'] else 'product_not_disclosed_in_notice'
        return result

    if products is None or documents is None:
        return

    @app.post('/api/products/{product_id}/dividends/preview')
    async def dividend_preview(request: DividendRequest, product_id: int = Path(gt=0)):
        if request.notice_keys is not None and any(key not in NOTICES for key in request.notice_keys):
            return JSONResponse(status_code=400, content={'code': 'disclosure_source_unknown'})
        product = await asyncio.to_thread(products.get, product_id)
        filing = product.get('filingNumber')
        filing_issue = ('product_filing_missing' if not filing else 'product_filing_mismatch'
                        if request.filing is not None and filing_key(request.filing) != filing_key(filing) else None)
        eligible = [key for key, notice in NOTICES.items() if notice.company == product['companyName']]
        requested = request.notice_keys or eligible
        bad_sources = [{'key': key, 'status': 'disclosure_company_mismatch'} for key in dict.fromkeys(requested)
                       if key not in eligible]
        keys = [key for key in dict.fromkeys(requested) if key in eligible]
        if not requested:
            bad_sources.append({'status': 'disclosure_source_unconfigured_for_company'})
        illustration, results = await asyncio.gather(
            get_illustration(documents, product, request),
            asyncio.gather(*(notices.read(key, request.source_mode) for key in keys)),
        )
        anniversary, date_issue = anniversary_for(request)
        history = history_for(product, request, [data for data, _ in results if data], anniversary, date_issue)
        failures = bad_sources + [failure for _, failure in results if failure]
        reads = [data['source'] for data, _ in results if data]
        if history:
            history_status = 'available'
        elif reads and not failures:
            history_status = 'product_not_disclosed_in_read_notices'
        else:
            history_status = 'disclosure_lookup_incomplete'
        calculation = estimate(request, illustration, history, anniversary, filing_issue)
        return {
            'schema': 'dividend-preview-v1', 'product': product_identity(product),
            'policy_year': request.policy_year, 'anniversary': anniversary, 'date_issue': date_issue,
            'illustration': illustration, 'historical_disclosures': history, 'historical_status': history_status,
            'disclosure_reads': reads,
            'disclosure_failures': failures, 'historical_scenario': calculation,
        }
