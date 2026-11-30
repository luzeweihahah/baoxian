import asyncio
import hashlib
import html
import json
import re
import uuid
from urllib.parse import urljoin, urlsplit, urlunsplit

from .association_detail import inspect_terms_pdf
from .company_adapter import normalize_text
from .company_gateway import CompanyHttpError
from .official_identity import resolve_official_rows

ENDPOINT = 'https://cws.aia.com.cn/mypage/productpublish/list'
DISCLOSURE = 'https://www.aia.com.cn/zh-cn/gongkaixinxipilou/jibenxinxi/chanpinjibenxinxi/'
DOCUMENTS = (('productItem', 'clause'), ('productInstruction', 'prospectus'), ('ratesTable', 'rate_table'), ('cashValueTable', 'cash_value_table'))
STATUS_QUERIES = {
    '在售': ('在售', 'zaishouchanpin', {'on_sale'}, ('在售',)),
    '停售': ('停售及其他', 'tingshoujiqita', {'stopped', 'off_sale', 'disabled'}, ('停售', '停用', '停售及其他')),
}
LATEST_VERSION_NOTICE = '说明：下述产品披露材料为最新版本'


def _read_page(body, page_index, page_size):
    parsed = json.loads(body)
    published = parsed.get('product_publish') if isinstance(parsed, dict) else None
    if (not isinstance(published, dict) or str(parsed.get('success')).lower() != 'true'
            or not isinstance(published.get('records'), list)):
        raise ValueError('友邦资料目录响应无效')
    rows = published['records']
    total = published.get('totalPage')
    index = published.get('index', page_index)
    size = published.get('pageSize', page_size)
    if not re.fullmatch(r'[0-9]+', str(total)) or str(index) != str(page_index) or str(size) != str(page_size):
        raise ValueError('友邦资料目录返回的分页参数无效')
    if len(rows) > page_size:
        raise ValueError('友邦资料目录返回的记录数超过请求页大小')
    return int(total), rows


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


def _attachments(row, product_ids, source_ref, source_status, page_url, snapshot, version_evidence):
    name = row['productName']
    attachments, failures = [], []
    for field, kind in DOCUMENTS:
        raw = row.get(field)
        if raw is None or isinstance(raw, str) and not raw.strip():
            continue
        reference = {**source_ref, 'field': field}
        url = _attachment_url(raw)
        if url is None:
            failures.append({'type': kind, 'productIds': product_ids, 'sourceRef': reference,
                             'url': page_url, 'raw': raw, 'code': 'invalid_attachment', 'status': 'search_failed',
                             'message': f'官网附件字段 {field} 有值但无法解析为下载地址'})
            continue
        candidate = {
            'productIds': product_ids, 'type': kind, 'title': f'{name} {kind}', 'downloadUrl': url,
            'sourcePageUrl': page_url, 'snapshotKind': 'api_response',
            'sourceText': f'{name} ({source_status}): {field}', 'snapshotHtml': snapshot,
            'sourceRef': reference,
            'matchStatus': 'ambiguous' if len(product_ids) > 1 else 'matched' if product_ids else 'unmatched',
        }
        if version_evidence:
            candidate.update(versionStatus='current', versionEvidence=version_evidence)
        attachments.append(candidate)
    return attachments, failures


class AiaAdapter:
    key = 'aia'

    def __init__(self, gateway, request_id_factory=None):
        self.gateway = gateway
        self.request_id_factory = request_id_factory or (lambda: str(uuid.uuid4()))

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
        if type(page_index) is not int or page_index < 0 or type(page_size) is not int or not 1 <= page_size <= 100:
            raise ValueError('友邦目录页码须为非负整数，每页条数须在 1 至 100 之间')
        if not isinstance(keyword, str):
            raise ValueError('友邦目录关键词须为字符串')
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

        body = json.dumps({'like': keyword, 'status': request_status, 'page': {'pageSize': page_size, 'index': page_index}}, ensure_ascii=False, separators=(',', ':'))
        request_id = self.request_id_factory()
        # The public frontend sorts JavaScript's UTF-16 code units before signing.
        units = body.encode('utf-16-be', 'surrogatepass')
        sorted_body = b''.join(sorted(units[i:i + 2] for i in range(0, len(units), 2))).decode('utf-16-be', 'replace')
        signature = hashlib.md5(('1qaz@WSX#$%&#' + sorted_body + '##' + request_id).encode('utf-8')).hexdigest().upper()
        request = {'method': 'POST', 'body': body, 'headers': {'content-type': 'application/json', 'origin': 'https://www.aia.com.cn', 'x-request-id': request_id, 'x-crp-sign': signature}}
        try:
            page = await self.gateway.fetch_page(ENDPOINT, request)
        except CompanyHttpError as error:
            return failed('http_error', str(error), httpStatus=error.status)
        except Exception as error:
            return failed('request_error', str(error))

        if not isinstance(page, dict):
            return failed('invalid_response', '友邦资料目录未返回可解析的响应正文')
        receipt['sourcePageUrl'] = page.get('url') or ENDPOINT
        receipt['contentType'] = page.get('contentType')
        if not isinstance(page.get('html'), str):
            return failed('invalid_response', '友邦资料目录未返回可解析的响应正文')
        try:
            total_pages, rows = _read_page(page['html'], page_index, page_size)
        except ValueError as error:
            return failed('invalid_response', str(error))
        receipt.update(totalPages=total_pages, rows=rows,
                       nextPageIndex=page_index + 1 if page_index + 1 < total_pages else None)
        if not rows and total_pages > 1:
            return failed('incomplete_page', '页面为空，但目录显示仍有结果')

        matched_ids, invalid_row_indexes = set(), []
        products_by_name = {}
        for product in status_products:
            products_by_name.setdefault(normalize_text(product['name']), []).append(product['id'])
        snapshot = '<pre>' + html.escape(page['html'], quote=False) + '</pre>'
        reference = {'entryUrl': entry_url, 'requestStatus': request_status, 'keyword': keyword,
                     'pageSize': page_size, 'pageIndex': page_index}
        # Both public entries explicitly label the materials as the latest versions.
        version_evidence = {'sourcePageUrl': entry_url, 'sourceText': LATEST_VERSION_NOTICE}
        for row_index, row in enumerate(rows):
            name = row.get('productName') if isinstance(row, dict) else None
            name_key = normalize_text(name) if isinstance(name, str) else ''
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
            identity_fields = [name_key, *(row.get(field) for field, _ in DOCUMENTS)]
            row_key = hashlib.sha256(json.dumps([sales_status, *identity_fields], ensure_ascii=False, sort_keys=True)
                                     .encode('utf-8')).hexdigest()
            source_ref = {**reference, 'rowIndex': row_index, 'rowKey': row_key}
            attachments, failures = _attachments(row, matches, source_ref, sales_status,
                                                 receipt['sourcePageUrl'], snapshot, version_evidence)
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
        if page_index >= max(1, total_pages) or (total_pages == 0 and rows):
            return failed('invalid_response', '友邦资料目录返回的页码或总页数与记录不符')
        if invalid_row_indexes:
            return failed('invalid_response', '官网行缺少可识别的产品名称', rowIndexes=invalid_row_indexes)
        receipt['status'] = 'complete' if page_index == 0 and receipt['nextPageIndex'] is None else 'partial'
        if receipt['status'] == 'complete':
            receipt['notFoundProductIds'] = [product_id for product_id in covered_ids if product_id not in matched_ids]
        return receipt

    async def _read_filing(self, url):
        result = await self.gateway.fetch_pdf(url)
        if not result['ok']:
            return {'status': 'failed', 'homepage': {'source_url': url, 'page': 1,
                                                     'reason': result['reason'], 'message': result['message']}}
        return await asyncio.to_thread(inspect_terms_pdf, result['body'], result['finalUrl'])

    async def discover_documents(self, company, products, *, read_filing=None, page_size=100, page_reader=None,
                                 name_key=None):
        read_page = page_reader or self.query_catalog
        rows, searched_pages, searched_statuses, page_failures = [], [], [], []
        searched_ids, found_ids = set(), set()
        for sales_status in STATUS_QUERIES:
            page_index = 0
            expected_total_pages = None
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
