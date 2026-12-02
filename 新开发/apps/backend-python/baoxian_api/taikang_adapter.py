"""Taikang's verified internet terms column; the main dropdown protocol is pending.

Keep the main entry in coverage so this partial adapter cannot imply that the
internet column exhausts the company's products or historical versions.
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
INTERNET_URL = ORIGIN + '/publicinfonew/specialinfo/internetinfonew/protermsnew/list_423_1.html'
HEADERS = ['序号', '产品名称', '条款', '报备文件编号', '备案编号/批复文号']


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
            CatalogEntry('main', '产品基本信息（协议待核）', MAIN_URL),
            CatalogEntry('internet_on_sale', '互联网在售产品', INTERNET_URL,
                         sales_status='在售', params={'table': 'tb_tab_1'}, missing_is_failure=False),
            CatalogEntry('internet_off_sale', '互联网停售产品', INTERNET_URL,
                         sales_status='停售', params={'table': 'tb_tab_2'}, missing_is_failure=False),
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
        if entry.key == 'main':
            return failed('unsupported_catalog_protocol', '产品基本信息行内附件及历史目录协议尚未核实；互联网栏目不替代该范围')
        soup = BeautifulSoup(response['html'], 'html.parser')
        table = soup.find('table', id=entry.params['table'])
        if table is None or [_text(th) for th in table.find_all('th')] != HEADERS:
            return failed('invalid_response', '互联网产品目录缺少已核实的表格或列头')
        rows, failures = [], []
        source_rows = [tr for tr in table.find_all('tr') if tr.find('td') is not None]
        for index, tr in enumerate(source_rows):
            cells = tr.find_all('td', recursive=False)
            if len(cells) != 5 or not _text(cells[1]):
                failures.append(CatalogFailure('invalid_row', '互联网目录行缺少名称或列', details={'rowIndex': index}))
                continue
            raw = dict(zip(('serial', 'name', 'clause', 'reportNumber', 'filingNumber'), map(_text, cells)))
            links = cells[2].find_all('a')
            attachments = []
            for item_index, link in enumerate(links):
                href = link.get('href')
                target = _attachment_url(source.url, href)
                attachments.append(Attachment('clause', str(item_index), 'clause',
                                   'available' if target else 'invalid', href, target, '条款'))
            if not links:
                attachments.append(Attachment('clause', '0', 'clause', 'empty' if not raw['clause'] else 'invalid', raw['clause']))
            identity = [raw['name'], raw['reportNumber'], raw['filingNumber']]
            ref = RowRef(entry.key, _digest(identity), _digest([identity, [a.raw for a in attachments]]))
            rows.append(CatalogRow(ref, raw['name'], source, tuple(attachments),
                                   version_evidence={'column': entry.label, 'scope': '互联网保险产品信息'},
                                   row_index=index, raw=raw))
        # The verified source has no active pagination. If the site adds one,
        # keep the rows but fail coverage until the new protocol is verified.
        if any(a.get('href', '').strip() not in ('', '#') and
               not a.get('href', '').lower().startswith('javascript:')
               for a in soup.select('.h-pagenums a')):
            failures.append(CatalogFailure('unsupported_pagination', '互联网栏目出现尚未核实的分页链接'))
        return CatalogPage(source, tuple(rows), failures=tuple(failures), observed_count=len(source_rows),
                           requested_url=entry.url, content_type=response.get('contentType'))
