"""Sunshine Life public disclosure protocol (not the group's P&C catalog).

The life homepage links to the group's type=sx disclosure. The group's
27db frontend module uses SM2 C1C3C2 for dataKey and SM4 ECB/PKCS7 for
request hex and response base64. No login or challenge solving is used.
"""

import base64
import html
import json
import secrets
from hashlib import sha256
from urllib.parse import urljoin, urlsplit

from gmssl import sm2, sm4

from .official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogQuery,
    CatalogRow, CatalogSource, ChildCatalogRef, RowRef,
)

ORIGIN = 'https://www.sinosig.com'
ENDPOINT = ORIGIN + '/app/webLifeProductInfo/list'
DIRECTORY = ORIGIN + '/v/pilu?type=sx&tabIndex=10001_26'
PUBLIC_KEY = ('b0d9adf5a8727d0b14bc98184f15c3fe4b491a7eb09c4cb07fd9c25982ddfc35'
              'd96a6aa5d516404327b67f96108ab87799d80e77137c24c998b04d4e0f44c5bf')
KINDS = {'条款': 'clause', '费率表': 'rate_table', '现价全表': 'cash_value_table',
         '产品说明书': 'prospectus'}
REQUIRED_FIELDS = tuple(KINDS.items())
KINDS['产品说明'] = 'prospectus'

def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _request(payload):
    # Frontend generates sixteen ASCII characters per anonymous page session.
    nonce = ''.join(secrets.choice('ABCDEFGHJKMNPQRSTWXYZabcdefhijkmnprstwxyz2345678') for _ in range(16))
    cipher = sm4.CryptSM4()
    cipher.set_key(nonce.encode(), sm4.SM4_ENCRYPT)
    encrypted = cipher.crypt_ecb(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()).hex()
    key = sm2.CryptSM2(private_key='', public_key=PUBLIC_KEY, mode=1).encrypt(nonce.encode()).hex()
    return nonce, {'method': 'POST', 'headers': {
        'Content-Type': 'application/json', 'accessKey': 'jtgw', 'nonce': nonce, 'dataKey': '04' + key,
    }, 'body': encrypted}


def _decode(body, nonce):
    # The service returns a JSON string containing base64 ciphertext.
    value = json.loads(body)
    if not isinstance(value, str):
        raise ValueError('阳光寿险目录未返回加密响应')
    cipher = sm4.CryptSM4()
    cipher.set_key(nonce.encode(), sm4.SM4_DECRYPT)
    data = json.loads(cipher.crypt_ecb(base64.b64decode(value, validate=True)).decode())
    if not isinstance(data, dict) or data.get('code') != 200 or data.get('bizNo', 0) != 0:
        raise ValueError('阳光寿险目录业务响应失败: ' + str(data))
    return data


def _source(url, value):
    return CatalogSource(url, '<pre>' + html.escape(json.dumps(value, ensure_ascii=False)) + '</pre>')


def _attachment(field, index, kind, raw, source_url, category=None):
    url = None
    if raw is None:
        status = 'missing'
    elif not isinstance(raw, dict):
        status = 'invalid'
    else:
        target = raw.get('url', raw.get('fileUrl'))
        status = 'missing' if target is None else 'empty' if target == '' else 'invalid'
        if isinstance(target, str) and target.strip():
            candidate = urljoin(source_url, target.strip())
            parts = urlsplit(candidate)
            if parts.scheme in ('http', 'https') and parts.hostname:
                url, status = candidate, 'available'
    return Attachment(field, str(index), kind, status, raw, url, category or field)


def _history_kind(name):
    for word, kind in [('现金价值', 'cash_value_table'), ('现价', 'cash_value_table'),
                       ('费率', 'rate_table'), ('说明书', 'prospectus'), ('条款', 'clause')]:
        if word in name:
            return kind
    return 'other_material'


class SunLifeAdapter:
    key = 'sun'

    def __init__(self, gateway):
        self.gateway = gateway

    def list_catalogs(self) -> tuple[CatalogEntry, ...]:
        return (
            CatalogEntry('on_sale', '在售', ENDPOINT, 1, True, '在售', params={'saleStatus': 1}),
            CatalogEntry('off_sale', '停售', ENDPOINT, 1, True, '停售', params={'saleStatus': 2}),
        )

    async def read_page(self, query: CatalogQuery) -> CatalogPage:
        entry = query.entry
        if query.parent is not None:
            if (entry.key != 'previous_versions' or query.parent.catalog_key not in {'on_sale', 'off_sale'}
                    or entry.url != ENDPOINT):
                raise ValueError('阳光寿险历史版本须来自产品基本信息行')
            return self._history(query)
        if entry not in self.list_catalogs():
            raise ValueError('阳光寿险仅支持产品基本信息目录')
        cursor = query.cursor if query.cursor is not None else entry.first_cursor
        if type(cursor) is not int or cursor < 1 or type(query.page_size) is not int or query.page_size < 1:
            raise ValueError('阳光寿险目录页码和页大小必须为正整数')
        nonce, request = _request({'current': cursor, 'size': query.page_size, 'productName': query.keyword,
                                   'riskId': 0, 'saleStatus': entry.params['saleStatus']})
        try:
            response = await self.gateway.fetch_page(entry.url, request)
        except Exception as error:
            return CatalogPage(CatalogSource(entry.url), requested_url=entry.url,
                               failures=(CatalogFailure('request_error', str(error) or type(error).__name__,
                                                        url=entry.url),))
        source = CatalogSource(response['url'], response['html'])
        try:
            data = _decode(response['html'], nonce)
            source = _source(response['url'], data)
            return self._api(query, cursor, source, data, response.get('contentType'))
        except (ValueError, TypeError, KeyError, AttributeError, IndexError) as error:
            return CatalogPage(source, requested_url=entry.url, content_type=response.get('contentType'),
                               failures=(CatalogFailure('invalid_response', str(error)),))

    def _api(self, query, cursor, source, data, content_type):
        page = data['data']
        records = page['records']
        if not isinstance(records, list) or any(type(page.get(k)) is not int or page[k] < 0 for k in ('total', 'pages', 'current', 'size')):
            raise ValueError('阳光寿险分页响应无效')
        rows, children, failures = [], [], []
        for index, raw in enumerate(records):
            try:
                name = raw['productName']
                key = str(raw['productCode'])
                if not isinstance(name, str) or not name.strip() or not key.strip():
                    raise ValueError('官网行缺少识别字段')
                # The live site reuses productCode, even across different names
                # with the same releaseTime. Preserve the source code and bind
                # each distinct disclosure to its content, not its page position.
                ref = RowRef(query.entry.key, key, _digest(raw))
                if not isinstance(raw.get('infoList'), list):
                    raise ValueError('官网行缺少 infoList')
                attachments = []
                for group_index, group in enumerate(raw['infoList']):
                    field = group['infoName']
                    if field == '往期版本':
                        continue
                    files = group.get('fileList')
                    if not isinstance(files, list):
                        raise ValueError('官网附件分组无 fileList')
                    attachments.extend(_attachment(field, f'{group_index}:{i}', KINDS.get(field, 'other_material'),
                                                   file, source.url) for i, file in enumerate(files))
                    if not files:
                        attachments.append(Attachment(field, str(group_index), KINDS.get(field, 'other_material'),
                                                      'empty', files, source_category=field))
                # Absent source categories remain missing, never fabricated as empty.
                present = {a.kind for a in attachments}
                attachments.extend(Attachment(field, 'missing', kind, 'missing')
                                   for field, kind in REQUIRED_FIELDS if kind not in present)
                historical = raw.get('previousTermsResult', {}).get('previousTerms', [])
                if not isinstance(historical, list):
                    raise ValueError('官网往期版本形状无效')
                visible = next((g for g in raw['infoList'] if g['infoName'] == '往期版本'), None)
                if visible and visible.get('fileList') and not historical:
                    failures.append(CatalogFailure('missing_history', '官网显示往期版本但没有版本分组', details={'rowKey': key}))
                if historical:
                    child = CatalogEntry('previous_versions', '往期版本', source.url,
                                         sales_status=query.entry.sales_status,
                                         params={'row': raw, 'groups': historical})
                    children.append(ChildCatalogRef(child, ref))
                attachments = tuple(attachments)
                evidence = {k: raw[k] for k in ('saleStatus', 'releaseTime', 'approvalNo', 'filingDocumentNumber') if k in raw}
                rows.append(CatalogRow(ref, name, source, attachments, version_evidence=evidence,
                                       row_index=index, raw=raw))
            except (ValueError, TypeError, KeyError, AttributeError) as error:
                failures.append(CatalogFailure('invalid_row', str(error), details={'rowIndex': index}))
        return CatalogPage(source, tuple(rows), tuple(children), cursor + 1 if cursor < page['pages'] else None,
                           page['total'], page['pages'], tuple(failures), len(records), page['current'],
                           requested_url=query.entry.url, content_type=content_type)

    def _history(self, query):
        raw = query.entry.params['row']
        source = _source(query.entry.url, raw)
        rows, failures = [], []
        for index, group in enumerate(query.entry.params['groups']):
            try:
                files = group['previousTerms']
                if not isinstance(files, list) or not files:
                    raise ValueError('官网往期版本无附件')
                attachments = tuple(_attachment('往期版本', i, _history_kind(f.get('fileName', '')),
                                                 f, source.url) for i, f in enumerate(files))
                rows.append(CatalogRow(RowRef('previous_versions', query.parent.row_key,
                                              _digest([query.parent.identity_key(), group])),
                                       raw['productName'], source, attachments, 'historical',
                                       {'stopTime': group.get('stopTime'), 'sourceLabel': '往期版本'},
                                       query.parent, index, group))
            except (ValueError, TypeError, KeyError, AttributeError) as error:
                failures.append(CatalogFailure('invalid_history', str(error), details={'rowIndex': index}))
        return CatalogPage(source, tuple(rows), failures=tuple(failures),
                           observed_count=len(query.entry.params['groups']))
