"""Product options in Taikang Life’s basic product disclosure.

Desktop coverage ends at the published tables, not the dynamic history API.
Material enabled/suspension attributes remain evidence independent of sales status.
"""

from hashlib import sha256
from json import dumps
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .company_gateway import CompanyHttpError
from .official_catalog import (
    Attachment, CatalogEntry, CatalogFailure, CatalogPage, CatalogQuery,
    CatalogRow, CatalogSource, RowRef,
)

ORIGIN = 'https://www.taikanglife.com'
MAIN_URL = ORIGIN + '/publicinfonew/basicnew/pubproduct/commonprodinfonew/list_542_1.html'
KINDS = {'clause': 'clause', 'direction': 'prospectus', 'rate': 'rate_table', 'cashValue': 'cash_value_table'}
STOP_NOTICE = '停售原因及后续服务措施'


def _digest(value):
    return sha256(dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _text(element):
    return ' '.join(element.stripped_strings)


def _attachment_url(source_url, href):
    if not isinstance(href, str) or not href.strip() or href.strip().startswith(('#', '?')):
        return None
    try:
        target = urljoin(source_url, href.strip())
        parsed = urlsplit(target)
        if parsed.scheme in ('http', 'https') and parsed.hostname and parsed.path:
            return target
    except ValueError:
        pass
    return None


class TaikangAdapter:
    key = 'taikang'

    def __init__(self, gateway):
        self.gateway = gateway

    def list_catalogs(self) -> tuple[CatalogEntry, ...]:
        return (
            CatalogEntry('main_on_sale', '产品基本信息在售', MAIN_URL, sales_status='在售', params={'table': 'tb_tab_1', 'select': 'saleFile'}),
            CatalogEntry('main_off_sale', '产品基本信息停售（2010年6月12日以来）', MAIN_URL, sales_status='停售', params={'table': 'tb_tab_2', 'select': 'stopSaleFile'}),
        )

    async def read_page(self, query: CatalogQuery) -> CatalogPage:
        entry = next((item for item in self.list_catalogs() if item == query.entry), None)
        if entry is None or query.parent is not None or query.cursor is not None:
            raise ValueError('泰康当前仅支持已核实的根目录首页')
        source = CatalogSource(entry.url)

        def failed(code, message, **details):
            return CatalogPage(source, failures=(CatalogFailure(code, message, entry.key,
                               query.cursor, source.url, details=details),), requested_url=entry.url)

        try:
            response = await self.gateway.fetch_page(entry.url)
        except CompanyHttpError as error:
            return failed('http_error', str(error), httpStatus=error.status)
        except Exception as error:
            return failed('request_error', str(error) or repr(error), errorType=type(error).__name__)
        if not isinstance(response, dict) or not isinstance(response.get('html'), str):
            return failed('invalid_response', '泰康目录未返回 HTML 正文')
        source = CatalogSource(response.get('url') or entry.url, response['html'], 'html')
        soup = BeautifulSoup(response['html'], 'html.parser')
        return self._desktop(entry, source, soup, response)

    def _desktop(self, entry, source, soup, response):
        table = soup.find('table', id=entry.params['table'])
        if table is None or not table.find('select', attrs={'name': entry.params['select']}):
            return CatalogPage(source, failures=(CatalogFailure('invalid_response', '桌面目录缺少产品选项组'),))
        rows, failures = [], []
        groups = table.find_all('select', attrs={'name': entry.params['select']})
        headers = [_text(th) for th in table.find('tr').find_all(['th', 'td'], recursive=False)]
        notice_column = headers.index(STOP_NOTICE) if STOP_NOTICE in headers else None
        date_column = headers.index('停售时间') if '停售时间' in headers else None
        for index, group in enumerate(groups):
            options = group.find_all('option', attrs={'filetype': True})
            ids = {o.get('name') for o in options}
            names = {o.get('productname') for o in options}
            if len(ids) != 1 or None in ids or len(names) != 1 or not all(names):
                failures.append(CatalogFailure('invalid_row', '选项组产品身份不一致', details={'rowIndex': index}))
                continue
            raw_options = [dict(o.attrs) for o in options]
            attachments = []
            for position, o in enumerate(options):
                field = o['filetype']
                target = _attachment_url(source.url, o.get('value'))
                if field not in KINDS:
                    failures.append(CatalogFailure('unknown_material', '未知材料类型', details={'fileType': field}))
                attachments.append(Attachment(field, str(position), KINDS.get(field, field),
                    'available' if target else 'empty' if not o.get('value') else 'invalid', dict(o.attrs), target, _text(o)))
            for field, kind in KINDS.items():
                if not any(a.field == field for a in attachments):
                    attachments.append(Attachment(field, 'missing', kind, 'missing'))
            cells = group.find_parent('tr').find_all('td', recursive=False)
            if notice_column is not None and notice_column < len(cells):
                for position, link in enumerate(cells[notice_column].select('a[href]')):
                    href, label = link['href'], _text(link)
                    target = _attachment_url(source.url, href)
                    attachments.append(Attachment(STOP_NOTICE, str(position), 'discontinuation_notice',
                                                  'available' if target else 'invalid',
                                                  {'href': href, 'label': label}, target, STOP_NOTICE))
            evidence = {'scope': entry.label, 'history': 'not_queried', 'offSaleDisclosureSince': '2010-06-12'}
            if date_column is not None and date_column < len(cells):
                evidence['offSaleDate'] = _text(cells[date_column])
            raw = {'productId': next(iter(ids)), 'salesStatus': entry.sales_status, 'options': raw_options,
                   'cells': [_text(td) for td in cells]}
            rows.append(CatalogRow(RowRef(entry.key, raw['productId'], _digest(raw_options)), next(iter(names)), source,
                tuple(attachments), version_evidence=evidence, row_index=index, raw=raw))
        if any(a.get('href', '').strip() not in ('', '#') and
               not a.get('href', '').lower().startswith('javascript:')
               for a in soup.select('.h-pagenums a')):
            failures.append(CatalogFailure('unsupported_pagination', '泰康产品基本信息出现尚未核实的分页链接'))
        return CatalogPage(source, tuple(rows), failures=tuple(failures), observed_count=len(groups), requested_url=entry.url,
                           content_type=response.get('contentType'))
