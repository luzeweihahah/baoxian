import html
import json
import math
from hashlib import sha256
from urllib.parse import urlencode, urljoin, urlsplit

from .company_adapter import normalize_text
from .official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogQuery, CatalogRow,
    CatalogSource, ChildCatalogRef, RowRef,
)

ORIGIN = 'https://www.e-chinalife.com'
PLUGIN = 'plugin/com.chinalife.yunque.ProductInfoPublish/service'
ENDPOINT = f'{ORIGIN}/jw/web/json/app/product_info_publish/{PLUGIN}'
DETAIL_ENDPOINT = f'{ORIGIN}/jw/web/json/{PLUGIN}'
DIRECTORY_PAGE = f'{ORIGIN}/jw/web/userview/product_info_publish/product_info_publish_page/_/sale?embed=true'
DIRECTORY_SCRIPT = f'{ORIGIN}/jw/web/app/product_info_publish/resources/insuranceList1.js'
FIELDS = (
    ('clause', 'clause'),
    ('productdescription', 'prospectus'),
    ('ratestable', 'rate_table'),
    ('cashvalue', 'cash_value_table'),
)
OTHER = ('othermessage', 'other_material', '其他材料')
NOTICE = ('stopsellmessage', 'discontinuation_notice', '停售相关信息')
ROOT_FIELDS = tuple((field, kind, None) for field, kind in FIELDS) + (OTHER,)
HISTORY_FIELDS = ROOT_FIELDS[:2] + (OTHER,)
DETAIL_FIELDS = {'category': 'c_category', 'risk': 'c_risk_level'}


def _attachment(row, field, kind, category):
    raw = row.get(field)
    url = None
    if field not in row:
        status = 'missing'
    elif raw is None or (isinstance(raw, str) and raw.strip() in ('', '/')):
        status = 'empty'
    else:
        status = 'invalid'
        if isinstance(raw, str):
            try:
                target = urljoin(DIRECTORY_PAGE, raw.strip())
                parts = urlsplit(target)
                if parts.scheme in ('http', 'https') and parts.hostname:
                    url, status = target, 'available'
            except ValueError:
                pass
    return Attachment(field, '0', kind, status, raw, url, category)


def _children(entry, ref, row):
    children = []
    if row.get('historyflag'):
        params = {'productName': row['productname'], 'remark': row.get('remark') or '', 'id': row['id']}
        children.append(CatalogEntry('history', '历史版本', ENDPOINT, first_cursor=1,
                                     sales_status=entry.sales_status, params=params, parent_history=True))
    if row.get('category') and row.get('hasmorelevel') == '1':
        children.append(CatalogEntry('category', '历史分类信息', DETAIL_ENDPOINT,
                                     sales_status=entry.sales_status,
                                     params={'category': row['id'], 'productName': row['productname']}))
    if row.get('hasriskinfo') == '1':
        children.append(CatalogEntry('risk', '风险等级信息', DETAIL_ENDPOINT,
                                     sales_status=entry.sales_status,
                                     params={'riskInfo': row['id'], 'productName': row['productname']}))
    return [ChildCatalogRef(child, ref) for child in children]


def _site_row(query, source, raw, row_index):
    entry = query.entry
    if not isinstance(raw, dict):
        return None
    if detail_field := DETAIL_FIELDS.get(entry.key):
        if not {'c_order', detail_field, 'c_stop_time'} <= raw.keys():
            return None
        # The detail frontend exposes display fields but no guaranteed row ID.
        content = json.dumps([query.parent.identity_key(), raw], ensure_ascii=False, sort_keys=True)
        key = str(raw['id']) if raw.get('id') else sha256(content.encode()).hexdigest()
        return CatalogRow(RowRef(entry.key, key, key), entry.params['productName'], source,
                          version_evidence=raw, parent=query.parent, row_index=row_index, raw=raw)
    name = raw.get('productname')
    key = raw.get('id')
    if not isinstance(name, str) or not name.strip() or not isinstance(key, str) or not key.strip():
        return None
    historical = entry.key == 'history'
    evidence = {field: raw[field] for field in
                ('issell', 'stop_sell_time', 'remark', 'historyflag', 'category', 'hasmorelevel', 'hasriskinfo')
                if field in raw}
    evidence['sourceUrl'] = DIRECTORY_SCRIPT
    evidence['sourceLabel'] = '历史版本材料' if historical else '最新版本信息'
    fields = HISTORY_FIELDS if historical else ROOT_FIELDS
    if entry.key == 'off_sale':
        fields += (NOTICE,)
    attachments = tuple(_attachment(raw, *field) for field in fields)
    return CatalogRow(RowRef(entry.key, key, key), name, source, attachments,
                      'historical' if historical else 'current', evidence, query.parent, row_index, raw)


def _decode_page(body, paginated):
    data = json.loads(body)
    if not paginated and isinstance(data, list):
        return data, None
    if paginated and isinstance(data, dict) and isinstance(data.get('list'), list):
        count = data.get('count')
        if (type(count) is int and count >= 0) or (isinstance(count, str) and count.isascii() and count.isdecimal()):
            return data['list'], int(count)
    raise ValueError('中国人寿资料目录响应无效')


class ChinaLifeAdapter:
    key = 'chinalife'

    def __init__(self, gateway):
        self.gateway = gateway

    def list_catalogs(self) -> tuple[CatalogEntry, ...]:
        return (
            CatalogEntry('on_sale', '在售', ENDPOINT, first_cursor=1, sales_status='在售', params={'type': 1}),
            CatalogEntry('off_sale', '停售', ENDPOINT, first_cursor=1, sales_status='停售', params={'type': 2}),
        )

    async def read_page(self, query: CatalogQuery) -> CatalogPage:
        entry = query.entry
        paginated = entry.key not in DETAIL_FIELDS
        cursor = query.cursor if query.cursor is not None else entry.first_cursor
        params = dict(entry.params)
        if paginated:
            if type(cursor) is not int or cursor < 1 or type(query.page_size) is not int or query.page_size < 1:
                raise ValueError('中国人寿目录页码和每页条数必须为正整数')
            params.update(page=cursor, pageSize=query.page_size)
        else:
            del params['productName']
        url = entry.url + '?' + urlencode(params)
        try:
            response = await self.gateway.fetch_page(url)
        except Exception as error:
            return CatalogPage(CatalogSource(url), failures=(CatalogFailure('request_error', str(error), url=url),))
        source = CatalogSource(response['url'], response['html'])
        try:
            raw_rows, total = _decode_page(response['html'], paginated)
        except ValueError as error:
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', str(error)),))

        # Row evidence can be retained through the existing HTML snapshot path.
        row_source = CatalogSource(source.url, '<pre>' + html.escape(source.snapshot, quote=False) + '</pre>')
        rows, children, failures = [], [], []
        for index, raw in enumerate(raw_rows):
            row = _site_row(query, row_source, raw, index)
            if row is None:
                failures.append(CatalogFailure('invalid_row', '官网行缺少识别字段', details={'rowIndex': index}))
                continue
            rows.append(row)
            if query.parent is None:
                children.extend(_children(entry, row.ref, raw))

        next_cursor = cursor + 1 if total is not None and cursor * query.page_size < total else None
        if query.parent is not None and not raw_rows and cursor == entry.first_cursor:
            failures.append(CatalogFailure('empty_child_catalog', '官网显示子目录入口，但响应无记录'))
        return CatalogPage(source, tuple(rows), tuple(children), next_cursor, total,
                           failures=tuple(failures), observed_count=len(raw_rows), requested_url=url,
                           content_type=response.get('contentType'))

    async def discover_documents(self, company, products):
        candidates, searched, number = [], [], 1
        page_failures = []
        while True:
            url = ENDPOINT + '?' + urlencode({'pageSize': 15, 'page': number, 'type': 1})
            try:
                page = await self.gateway.fetch_page(url)
                data = json.loads(page['html'])
                try:
                    count = float(data.get('count'))
                except (TypeError, ValueError):
                    raise ValueError('中国人寿资料目录响应无效')
                if not isinstance(data.get('list'), list) or not math.isfinite(count):
                    raise ValueError('中国人寿资料目录响应无效')
            except Exception as error:
                if number == 1:
                    raise
                page_failures.append({'url': url, 'message': f'第 {number} 页读取失败：{error}'})
                break
            searched.append(page['url'])
            if not data['list'] and (number - 1) * 15 < count:
                page_failures.append({'url': url, 'message': f'第 {number} 页为空，但目录显示仍有结果'})
                break
            snapshot = '<pre>' + html.escape(page['html'], quote=False) + '</pre>'
            for row in data['list']:
                if not isinstance(row, dict) or not isinstance(row.get('productname'), str): continue
                matches = [product for product in products if normalize_text(product['name']) == normalize_text(row['productname'])]
                if not matches: continue
                for field, kind in FIELDS:
                    raw = row.get(field)
                    if not isinstance(raw, str) or not raw.strip() or raw == '/': continue
                    target = urljoin(page['url'], raw.strip())
                    if urlsplit(target).scheme not in ('http', 'https'): continue
                    candidates.append({'productIds': [product['id'] for product in matches], 'type': kind, 'title': f"{row['productname']} {kind}", 'downloadUrl': target, 'sourcePageUrl': page['url'], 'snapshotKind': 'api_response', 'sourceText': f"{row['productname']}: {field}", 'snapshotHtml': snapshot})
            if not data['list'] or number * 15 >= count: break
            number += 1
        return {'candidates': candidates, 'searchedPages': searched, 'pageFailures': page_failures}
