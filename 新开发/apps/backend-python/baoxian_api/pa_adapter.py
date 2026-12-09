"""Public Ping An Life product arrays; requests use the shared HTTP gateway."""
import json
import re
from dataclasses import replace
from urllib.parse import urlencode

from .official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogRow,
    CatalogSource, ChildCatalogRef, RowRef,
)

ORIGIN = 'https://life.pingan.com'
API = ORIGIN + '/ilife-home/product/'
DIRECTORY = ORIGIN + '/gongkaixinxipilu/baoxianchanpinmulujitiaokuan.jsp'
SCRIPT = ORIGIN + '/app_js/xinxipilu/gongkaixinxipilu_baoxianchanpin.js'
FIELDS = (
    ('clauseContent', '1', 'clause', '产品条款'),
    ('premAttachment', '2', 'rate_table', '产品费率表'),
    ('recordList', '4', 'other_material', '备案产品清单表'),
    ('actuaryInstruction', '5', 'other_material', '总精算师声明书'),
    ('legalPerson', '6', 'other_material', '法律责任人声明书'),
    ('productInstruction', '7', 'prospectus', '产品说明书'),
    ('approveList', '8', 'other_material', '审批产品清单表及申请表'),
    ('existResvAttachment', '12', 'cash_value_table', '产品现金价值全表'),
)


def _attachment(raw, field, number, kind, label):
    value = raw.get(field)
    status = 'missing' if field not in raw else 'invalid'
    if value in ('0', 0, '', None) and field in raw:
        status = 'empty'
    if value in ('1', 1):
        status = 'available'
    # The public JSP renders a clause link unconditionally for pre-2017 rows.
    if field == 'clauseContent' and isinstance(raw.get('date'), str) and raw['date'] < '2017-04-01':
        status = 'available'
    params = {'planCode': raw.get('actualPlanCode') or raw['planCode'],
              'versionNo': raw['versionNo'], 'attachmentType': number}
    url = API + 'getPlanClausePdf?' + urlencode(params) if status == 'available' else None
    return Attachment(field, number, kind, status, value, url, label)


class PingAnLifeAdapter:
    key = 'pa'

    def __init__(self, gateway):
        self.gateway = gateway

    def list_catalogs(self):
        return tuple(
            CatalogEntry(f'products_{sale}', f'产品基本信息·{status}', API + 'getProductList',
                         sales_status=status, supports_keyword=True,
                         params={'isOnlyNew': 'Y', 'planCode': '', 'planDesc': '',
                                                     'isOrNotSale': sale, 'planSalesStatus': sale,
                                                     'sourceCode': 'ilife-core'})
            for sale, status in (('Y', '在售'), ('N', '停售'))
        )

    async def read_page(self, query):
        entry = query.entry
        if query.parent is None:
            in_scope = entry in self.list_catalogs()
        else:
            in_scope = (
                query.parent.catalog_key in {root.key for root in self.list_catalogs()}
                and entry.key == 'history_' + query.parent.catalog_key
                and entry.url == API + 'getOldProductInfo'
                and entry.params == {'planCode': query.parent.row_key, 'isOnlyNew': 'N'}
            )
        if not in_scope:
            raise ValueError('平安目录须来自产品基本信息或其产品行内历史版本')
        params = dict(entry.params)
        keyword = query.keyword.strip()
        if query.parent is None and keyword:
            field = 'planDesc' if re.search(r'[\u4e00-\u9fa5]', keyword) else 'planCode'
            params[field] = keyword
        request = {'method': 'POST', 'headers': {'Content-Type': 'application/json'},
                   'body': json.dumps(params, ensure_ascii=False)}
        try:
            response = await self.gateway.fetch_page(entry.url, request)
        except Exception as error:
            return CatalogPage(CatalogSource(entry.url), failures=(
                CatalogFailure('request_error', str(error), url=entry.url),))
        source = CatalogSource(response['url'], response['html'])
        try:
            data = json.loads(response['html'])
            if not isinstance(data, dict) or data.get('CODE') != '00' or not isinstance(data.get('DATA'), list):
                raise ValueError('平安人寿目录响应失败或结构无效')
            raw_rows = data['DATA']
        except ValueError as error:
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', str(error)),))
        rows, children, failures = [], [], []
        for index, raw in enumerate(raw_rows):
            if not isinstance(raw, dict) or any(not isinstance(raw.get(k), str) or not raw[k].strip()
                                               for k in ('planCode', 'versionNo', 'clauseName')):
                failures.append(CatalogFailure('invalid_row', '官网行缺少产品代码、版本或名称', details={'rowIndex': index}))
                continue
            ref = RowRef(entry.key, raw['planCode'], raw['versionNo'])
            evidence = {k: raw[k] for k in ('versionCount', 'startDate', 'endDate', 'planSalesStatus',
                        'sccode', 'planSalesChannel', 'riskLevelList', 'productLevel') if k in raw}
            evidence['sourceUrl'] = SCRIPT
            history = query.parent is not None
            # getOldProductInfo includes all versions, including the current one.
            if history:
                version_status = 'current' if raw['versionNo'] == query.parent.version_key else 'historical'
            else:
                version_status = 'current'
            sales_status = raw.get('planSalesStatus')
            if sales_status not in ('在售', '停售'):
                sales_status = None
            row = CatalogRow(ref, raw['clauseName'], source,
                             tuple(_attachment(raw, *field) for field in FIELDS),
                             version_status, evidence, query.parent, index, raw, sales_status=sales_status)
            current_echo = (
                history and version_status == 'current' and raw['planCode'] == query.parent.row_key
                and sales_status is not None and sales_status == entry.sales_status
            )
            if not history or current_echo:
                row = replace(row, equivalence_key=json.dumps(
                    ['pa', raw['planCode'], raw['versionNo'], sales_status or entry.sales_status], ensure_ascii=False))
            rows.append(row)
            if not history:
                count = str(raw.get('versionCount', ''))
                if count.isdecimal() and int(count) > 1:
                    child = CatalogEntry('history_' + entry.key, '历史版本', API + 'getOldProductInfo',
                                         sales_status=entry.sales_status,
                                         params={'planCode': raw['planCode'], 'isOnlyNew': 'N'})
                    children.append(ChildCatalogRef(child, ref))
        if query.parent and not raw_rows:
            failures.append(CatalogFailure('empty_child_catalog', '公开历史入口返回空数组'))
        return CatalogPage(source, tuple(rows), tuple(children), failures=tuple(failures),
                           observed_count=len(raw_rows), requested_url=entry.url,
                           content_type=response.get('contentType'))
