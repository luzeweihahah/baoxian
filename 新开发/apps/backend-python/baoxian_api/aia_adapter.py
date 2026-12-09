import hashlib
import html
import json
import re
import uuid
from dataclasses import dataclass, replace
from urllib.parse import urljoin, urlsplit, urlunsplit

from .association_detail import inspect_terms_pdf
from .company_adapter import normalize_text
from .company_gateway import CompanyHttpError
from .official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogQuery, CatalogRow, CatalogSource, RowRef,
)
from .official_identity import read_official_filing, resolve_official_rows

ENDPOINT = 'https://cws.aia.com.cn/mypage/productpublish/list'
DISCLOSURE = 'https://www.aia.com.cn/zh-cn/gongkaixinxipilou/jibenxinxi/chanpinjibenxinxi/'
DOCUMENTS = (('productItem', 'clause'), ('productInstruction', 'prospectus'), ('ratesTable', 'rate_table'), ('cashValueTable', 'cash_value_table'))
FOLLOW_UP_SERVICE = '停售时间、停售原因及后续服务措施'
STATUS_QUERIES = {
    '在售': ('在售', 'zaishouchanpin', {'on_sale'}, ('在售',)),
    '停售': ('停售及其他', 'tingshoujiqita', {'stopped', 'off_sale', 'disabled'}, ('停售', '停用', '停售及其他')),
}
LATEST_VERSION_NOTICE = '说明：下述产品披露材料为最新版本'


@dataclass(frozen=True)
class _AiaPage:
    url: str | None = None
    content_type: str | None = None
    snapshot: str | None = None
    total_pages: int | None = None
    rows: tuple[object, ...] = ()
    failure: CatalogFailure | None = None
    observed_cursor: int | None = None
    reported_total: int | None = None


def _read_page(body, page_index, page_size):
    parsed = json.loads(body)
    published = parsed.get('product_publish') if isinstance(parsed, dict) else None
    if (not isinstance(published, dict) or str(parsed.get('success')).lower() != 'true'
            or not isinstance(published.get('records'), list)):
        raise ValueError('友邦资料目录响应无效')
    rows = published['records']
    total = published.get('totalPage')
    records_total = published.get('total')
    index = published.get('index', page_index)
    size = published.get('pageSize', page_size)
    if not re.fullmatch(r'[0-9]+', str(total)) or str(index) != str(page_index) or str(size) != str(page_size):
        raise ValueError('友邦资料目录返回的分页参数无效')
    if len(rows) > page_size:
        raise ValueError('友邦资料目录返回的记录数超过请求页大小')
    if records_total is not None and not re.fullmatch(r'[0-9]+', str(records_total)):
        raise ValueError('友邦资料目录返回的记录总数无效')
    return (int(total), rows, int(index) if 'index' in published else None,
            int(records_total) if records_total is not None else None)


def _page_failure(receipt, code, message, **details):
    scope = receipt['queryScope']
    return {
        'url': receipt['sourcePageUrl'] or ENDPOINT, 'code': code,
        'productIds': scope['productIds'], 'queryScope': scope,
        'message': f"友邦{scope['salesStatus']}目录第 {scope['pageIndex'] + 1} 页读取失败：{message}",
        **details,
    }


def _attachment_url(raw):
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if value.startswith(('#', '?', '{', '[')) or any(ord(character) < 32 for character in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme and (parsed.scheme not in ('http', 'https') or not parsed.hostname):
            return None
        if not parsed.path or parsed.path.endswith('/'):
            return None
        if not parsed.path.lower().endswith('.pdf'):
            value = urlunsplit(parsed._replace(path=parsed.path + '.pdf'))
        url = urljoin('https://www.aia.com.cn/content/dam/cn/zh-cn/docs/public-disclosure/', value)
        parsed = urlsplit(url)
        if parsed.hostname and not any(character.isspace() for character in parsed.netloc):
            return url
    except ValueError:
        return None


def _attachment(row, field, kind, *, source_category=None):
    raw = row.get(field)
    if field not in row:
        status, url = 'missing', None
    elif raw is None or isinstance(raw, str) and not raw.strip():
        status, url = 'empty', None
    else:
        url = _attachment_url(raw)
        status = 'available' if url else 'invalid'
    return Attachment(field, '0', kind, status, raw, url, source_category)


def _name_key(row):
    name = row.get('productName') if isinstance(row, dict) else None
    return normalize_text(name) if isinstance(name, str) else ''


def _row_key(sales_status, name_key, row):
    # The public response has no row ID. The four document paths distinguish
    # same-name disclosures and stay with the row when it moves between pages.
    identity = [sales_status, name_key, *(row.get(field) for field, _ in DOCUMENTS)]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def _version_evidence(entry_url):
    return {'sourcePageUrl': entry_url, 'sourceText': LATEST_VERSION_NOTICE}


def _invalid_row_failure(indexes):
    return CatalogFailure('invalid_response', '官网行缺少可识别的产品名称', details={'rowIndexes': indexes})


def _attachments(row, product_ids, source_ref, source_status, page_url, snapshot, version_evidence):
    name = row['productName']
    attachments, failures = [], []
    for field, kind in DOCUMENTS:
        attachment = _attachment(row, field, kind)
        if attachment.status in ('missing', 'empty'):
            continue
        reference = {**source_ref, 'field': field}
        if attachment.status == 'invalid':
            failures.append({'type': kind, 'productIds': product_ids, 'sourceRef': reference,
                             'url': page_url, 'raw': attachment.raw, 'code': 'invalid_attachment', 'status': 'search_failed',
                             'message': f'官网附件字段 {field} 有值但无法解析为下载地址'})
            continue
        candidate = {
            'productIds': product_ids, 'type': kind, 'title': f'{name} {kind}', 'downloadUrl': attachment.url,
            'sourcePageUrl': page_url, 'snapshotKind': 'api_response',
            'sourceText': f'{name} ({source_status}): {field}', 'snapshotHtml': snapshot,
            'sourceRef': reference,
            'matchStatus': 'ambiguous' if len(product_ids) > 1 else 'matched' if product_ids else 'unmatched',
        }
        if version_evidence:
            candidate.update(versionStatus='current', versionEvidence=version_evidence)
        attachments.append(candidate)
    return attachments, failures


def _validate_paging(page_index, page_size, keyword):
    if type(page_index) is not int or page_index < 0 or type(page_size) is not int or not 1 <= page_size <= 100:
        raise ValueError('友邦目录页码须为非负整数，每页条数须在 1 至 100 之间')
    if not isinstance(keyword, str):
        raise ValueError('友邦目录关键词须为字符串')


class AiaAdapter:
    key = 'aia'

    def __init__(self, gateway, request_id_factory=None):
        self.gateway = gateway
        self.request_id_factory = request_id_factory or (lambda: str(uuid.uuid4()))

    def list_catalogs(self) -> tuple[CatalogEntry, ...]:
        return tuple(CatalogEntry(status, label, DISCLOSURE + path, first_cursor=0,
                                  supports_keyword=True, sales_status=status, missing_is_failure=False)
                     for status, (label, path, _, _) in STATUS_QUERIES.items())

    async def read_page(self, query: CatalogQuery) -> CatalogPage:
        entry = next((entry for entry in self.list_catalogs() if entry.key == query.entry.key), None)
        if entry is None or query.parent is not None:
            raise ValueError('友邦只支持在售及停售根目录')
        index = entry.first_cursor if query.cursor is None else query.cursor
        _validate_paging(index, query.page_size, query.keyword)
        page = await self._fetch_catalog_page(entry.label, index, query.page_size, query.keyword)
        source = CatalogSource(page.url or ENDPOINT, page.snapshot)
        version_evidence = _version_evidence(entry.url)
        rows, invalid = [], []
        for row_index, raw in enumerate(page.rows):
            name_key = _name_key(raw)
            if not name_key:
                invalid.append(row_index)
                continue
            attachments = tuple(_attachment(raw, field, kind) for field, kind in DOCUMENTS)
            if entry.sales_status == '停售' or 'followUpService' in raw:
                attachments += (_attachment(raw, 'followUpService', 'stop_sale_notice',
                                            source_category=FOLLOW_UP_SERVICE),)
            ref = RowRef(entry.key, _row_key(entry.sales_status, name_key, raw), 'current')
            rows.append(CatalogRow(ref, raw['productName'], source, attachments, version_status='current',
                                   version_evidence=version_evidence, row_index=row_index, raw=raw,
                                   receipt_key=ref.row_key))
        failures = [page.failure] if page.failure else []
        if invalid:
            failures.append(_invalid_row_failure(invalid))
        next_cursor = index + 1 if page.total_pages is not None and index + 1 < page.total_pages else None
        return CatalogPage(source, tuple(rows), next_cursor=next_cursor, reported_pages=page.total_pages,
                           reported_total=page.reported_total,
                           failures=tuple(replace(failure, entry_key=entry.key, cursor=index, url=source.url)
                                          for failure in failures),
                           observed_count=len(page.rows), observed_cursor=page.observed_cursor,
                           keyword_mode='server' if query.keyword else 'none', requested_url=ENDPOINT,
                           content_type=page.content_type)

    async def _fetch_catalog_page(self, request_status, page_index, page_size, keyword):
        body = json.dumps({'like': keyword, 'status': request_status, 'page': {'pageSize': page_size, 'index': page_index}},
                          ensure_ascii=False, separators=(',', ':'))
        request_id = self.request_id_factory()
        # The public frontend sorts JavaScript's UTF-16 code units before signing.
        units = body.encode('utf-16-be', 'surrogatepass')
        sorted_body = b''.join(sorted(units[i:i + 2] for i in range(0, len(units), 2))).decode('utf-16-be', 'replace')
        signature = hashlib.md5(('1qaz@WSX#$%&#' + sorted_body + '##' + request_id).encode('utf-8')).hexdigest().upper()
        request = {'method': 'POST', 'body': body, 'headers': {'content-type': 'application/json', 'origin': 'https://www.aia.com.cn', 'x-request-id': request_id, 'x-crp-sign': signature}}
        try:
            page = await self.gateway.fetch_page(ENDPOINT, request)
        except CompanyHttpError as error:
            return _AiaPage(failure=CatalogFailure('http_error', str(error), details={'httpStatus': error.status}))
        except Exception as error:
            return _AiaPage(failure=CatalogFailure('request_error', str(error)))

        if not isinstance(page, dict):
            return _AiaPage(failure=CatalogFailure('invalid_response', '友邦资料目录未返回可解析的响应正文'))
        url, content_type = page.get('url') or ENDPOINT, page.get('contentType')
        if not isinstance(page.get('html'), str):
            return _AiaPage(url, content_type, failure=CatalogFailure(
                'invalid_response', '友邦资料目录未返回可解析的响应正文'))
        snapshot = '<pre>' + html.escape(page['html'], quote=False) + '</pre>'
        try:
            total_pages, rows, observed_cursor, reported_total = _read_page(page['html'], page_index, page_size)
        except ValueError as error:
            return _AiaPage(url, content_type, snapshot, failure=CatalogFailure('invalid_response', str(error)))
        failure = None
        if not rows and total_pages > 1:
            failure = CatalogFailure('incomplete_page', '页面为空，但目录显示仍有结果')
        elif page_index >= max(1, total_pages) or (total_pages == 0 and rows):
            failure = CatalogFailure('invalid_response', '友邦资料目录返回的页码或总页数与记录不符')
        elif reported_total is not None and (len(rows) > reported_total
                                              or (total_pages <= 1 and len(rows) != reported_total)):
            failure = CatalogFailure('pagination_mismatch', '友邦资料目录记录数与报告总量不符',
                                     details={'reportedTotal': reported_total, 'observedCount': len(rows)})
        return _AiaPage(url, content_type, snapshot, total_pages, tuple(rows), failure, observed_cursor, reported_total)

    async def query_catalog(self, company, products, *, sales_status, page_index=0, page_size=100, keyword='',
                            cross_directory=False):
        """Read one zero-based page. Reuse the same scope when following nextPageIndex.

        Aggregate coverage using queryScope.productIds, also echoed by any failure.
        It includes status products whose names contain the literal keyword, or the
        full status group for an empty keyword. Only a successful first page with
        no next page covers that full query on its own. Returned rows can match
        any product in the status group by normalized name.
        """
        if not isinstance(sales_status, str) or sales_status not in STATUS_QUERIES:
            raise ValueError('友邦目录销售状态须为在售或停售')
        _validate_paging(page_index, page_size, keyword)
        request_status, entry_path, product_statuses, row_statuses = STATUS_QUERIES[sales_status]
        status_products = [product for product in products
                           if cross_directory or product.get('salesStatus') in product_statuses]
        covered_ids = [product['id'] for product in status_products if keyword in product['name']]
        covered_id_set = set(covered_ids)
        entry_url = DISCLOSURE + entry_path
        receipt = {
            'status': 'unsearched',
            'queryScope': {
                'companyId': company.get('id'), 'salesStatus': sales_status, 'requestStatus': request_status,
                'pageIndex': page_index, 'pageSize': page_size, 'keyword': keyword, 'productIds': covered_ids,
            },
            'entryUrl': entry_url, 'requestedUrl': ENDPOINT, 'sourcePageUrl': None, 'contentType': None,
            'totalPages': None, 'nextPageIndex': None, 'rows': [], 'unmatchedRows': [], 'candidates': [],
            'matchedProductIds': [], 'notFoundProductIds': [],
            'unsearchedProductIds': [product['id'] for product in products if product['id'] not in covered_id_set],
            'failure': None, 'identityRows': [], 'attachmentFailures': [],
        }
        if not status_products:
            return receipt

        def failed(code, message, **details):
            receipt['status'] = 'failed'
            receipt['failure'] = _page_failure(receipt, code, message, **details)
            return receipt

        page = await self._fetch_catalog_page(request_status, page_index, page_size, keyword)
        receipt.update(sourcePageUrl=page.url, contentType=page.content_type)
        if page.total_pages is None:
            return failed(page.failure.code, page.failure.message, **page.failure.details)
        total_pages, rows = page.total_pages, list(page.rows)
        receipt.update(totalPages=total_pages, reportedTotal=page.reported_total, rows=rows,
                       nextPageIndex=page_index + 1 if page_index + 1 < total_pages else None)
        if page.failure and page.failure.code == 'incomplete_page':
            return failed(page.failure.code, page.failure.message)

        matched_ids, invalid_row_indexes = set(), []
        products_by_name = {}
        for product in status_products:
            products_by_name.setdefault(normalize_text(product['name']), []).append(product['id'])
        reference = {'entryUrl': entry_url, 'requestStatus': request_status, 'keyword': keyword,
                     'pageSize': page_size, 'pageIndex': page_index}
        # Both public entries explicitly label the materials as the latest versions.
        version_evidence = _version_evidence(entry_url)
        for row_index, row in enumerate(rows):
            name_key = _name_key(row)
            if not name_key:
                receipt['unmatchedRows'].append(row)
                invalid_row_indexes.append(row_index)
                continue
            row_status = row.get('productStatus')
            in_status = not row_status or row_status in row_statuses
            matches = products_by_name.get(name_key, []) if in_status or cross_directory else []
            if not matches:
                receipt['unmatchedRows'].append(row)
            matched_ids.update(matches)
            row_key = _row_key(sales_status, name_key, row)
            source_ref = {**reference, 'rowIndex': row_index, 'rowKey': row_key}
            attachments, failures = _attachments(row, matches, source_ref, sales_status,
                                                 receipt['sourcePageUrl'], page.snapshot, version_evidence)
            receipt['candidates'].extend(attachments)
            receipt['attachmentFailures'].extend(failures)
            if matches:
                terms_url = next((item['downloadUrl'] for item in attachments if item['type'] == 'clause'), None)
                receipt['identityRows'].append({'nameKey': name_key, 'rowKey': row_key, 'sourceRef': source_ref,
                                                'termsUrl': terms_url, 'candidates': attachments,
                                                'attachmentFailures': failures})

        receipt['matchedProductIds'] = [product['id'] for product in status_products if product['id'] in matched_ids]
        receipt['unsearchedProductIds'] = [product_id for product_id in receipt['unsearchedProductIds']
                                           if product_id not in matched_ids]
        if page.failure:
            return failed(page.failure.code, page.failure.message, **page.failure.details)
        if invalid_row_indexes:
            failure = _invalid_row_failure(invalid_row_indexes)
            return failed(failure.code, failure.message, **failure.details)
        receipt['status'] = 'complete' if page_index == 0 and receipt['nextPageIndex'] is None else 'partial'
        if receipt['status'] == 'complete':
            receipt['notFoundProductIds'] = [product_id for product_id in covered_ids if product_id not in matched_ids]
        return receipt

    async def _read_filing(self, url):
        return await read_official_filing(self.gateway, url, inspect=inspect_terms_pdf)

    async def discover_documents(self, company, products, *, read_filing=None, page_size=100, page_reader=None,
                                 name_key=None):
        read_page = page_reader or self.query_catalog
        rows, searched_pages, searched_statuses, page_failures = [], [], [], []
        searched_ids, found_ids = set(), set()
        for sales_status in STATUS_QUERIES:
            page_index = 0
            expected_total_pages = None
            reported_totals = set()
            observed_count = 0
            while page_index is not None:
                receipt = await read_page(company, products, sales_status=sales_status, page_index=page_index,
                                          page_size=page_size, cross_directory=True)
                if receipt['status'] == 'unsearched':
                    break
                product_ids = receipt['queryScope']['productIds']
                total_pages = receipt['totalPages']
                if total_pages is not None:
                    searched_pages.append(receipt['sourcePageUrl'])
                    searched_ids.update(product_ids)
                    if sales_status not in searched_statuses:
                        searched_statuses.append(sales_status)
                rows.extend(receipt['identityRows'])
                found_ids.update(receipt['matchedProductIds'])
                observed_count += len(receipt['rows'])
                if receipt.get('reportedTotal') is not None:
                    reported_totals.add(receipt['reportedTotal'])
                if page_index == 0:
                    expected_total_pages = total_pages
                elif total_pages is not None and total_pages != expected_total_pages:
                    page_failures.append(_page_failure(
                        receipt, 'pagination_mismatch', f'首页报告 {expected_total_pages} 页，当页报告 {total_pages} 页',
                        expectedTotalPages=expected_total_pages, actualTotalPages=total_pages,
                    ))
                    break
                if receipt['failure']:
                    page_failures.append(receipt['failure'])
                    break
                page_index = receipt['nextPageIndex']
                changed_total = len(reported_totals) > 1
                short_walk = page_index is None and reported_totals and observed_count not in reported_totals
                if changed_total or short_walk:
                    page_failures.append(_page_failure(
                        receipt, 'pagination_mismatch' if changed_total else 'terminal_count_mismatch',
                        '官网报告总量与已读取完整目录的记录数不符',
                        reportedTotals=sorted(reported_totals), observedCount=observed_count,
                    ))
                    break
        relevant_rows = [row for row in rows if name_key is None or row['nameKey'] == name_key]
        candidates, attachment_failures, unconfirmed = await resolve_official_rows(
            products, relevant_rows, page_failures, read_filing or self._read_filing,
        )
        missing_ids = searched_ids - found_ids if not page_failures else set()
        return {
            'candidates': candidates,
            'searchedPages': searched_pages,
            'searchedSalesStatuses': searched_statuses,
            'searchedProductIds': [product['id'] for product in products if product['id'] in searched_ids],
            'notFoundProductIds': [product['id'] for product in products if product['id'] in missing_ids],
            'unsearchedProductIds': [],
            'pageFailures': page_failures,
            'attachmentFailures': attachment_failures,
            'unconfirmedOfficialIdentities': unconfirmed,
        }
