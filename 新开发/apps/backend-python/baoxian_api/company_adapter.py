import re
import unicodedata
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .official_catalog import CatalogEntry, CatalogFailure, CatalogPage, CatalogSource


def normalize_text(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', value)).lower()


def detect_type(text):
    value = normalize_text(text)
    kinds = []
    if '现金价值' in value: kinds.append('cash_value_table')
    if '费率' in value: kinds.append('rate_table')
    if '说明书' in value or '产品说明' in value: kinds.append('prospectus')
    if '条款' in value: kinds.append('clause')
    return kinds[0] if len(kinds) == 1 else None


def matching_products(text, products):
    value = normalize_text(text)
    return [product for product in products if normalize_text(product['name']) and normalize_text(product['name']) in value]


def looks_like_product_page(url):
    path = urlsplit(url).path.lower()
    if re.search(r'list|disclosure|category|column|search|index|product(s)?/?$', path):
        return False
    return bool(re.search(r'info_itemid|/cpzx/|/products?/[^/]+\.(html|shtml)', path))


class CompanyAdapter:
    def __init__(self, key, gateway):
        self.key = key
        self.gateway = gateway

    def for_company(self, company, products):
        return _CompanyHtmlCatalog(self, company, products)

    async def discover_documents(self, company, products):
        configured_entry = company.get('documentEntryUrl')
        entry_url = configured_entry or company.get('officialSiteUrl')
        if not entry_url:
            raise ValueError('公司未配置官网')
        entry = await self.gateway.fetch_page(entry_url)
        searched, candidates, failures = [entry['url']], [], []
        visited, candidate_keys, product_pages = set(), set(), {}

        def directory_links(page, labels):
            links = []
            host = urlsplit(page['url']).hostname
            for element in BeautifulSoup(page['html'], 'html.parser').select('a[href]'):
                if normalize_text(element.get_text()) not in labels:
                    continue
                target = urljoin(page['url'], element['href'])
                link = urlsplit(target)
                if (link.scheme in ('http', 'https') and link.hostname == host
                        and target != page['url'] and target not in links):
                    links.append(target)
            return links

        async def fetch_link(url):
            try:
                page = await self.gateway.fetch_page(url)
            except Exception as error:
                failures.append({'url': url, 'message': str(error)})
                return None
            searched.append(page['url'])
            return page

        def candidate(page, title, href, kind, matches, official=None, shared=False):
            url = urljoin(page['url'], href)
            if urlsplit(url).scheme not in ('http', 'https'):
                return
            ids = [product['id'] for product in matches]
            key = (url, page['url'], kind, tuple(ids))
            if key in candidate_keys:
                return
            candidate_keys.add(key)
            item = {'productIds': ids, 'type': kind, 'title': title.strip() or f'{kind} 文件', 'downloadUrl': url, 'sourcePageUrl': page['url'], 'snapshotHtml': page['html']}
            if official: item['officialProductUrl'] = official
            if shared: item['shared'] = True
            if title.strip(): item['sourceText'] = title.strip()
            candidates.append(item)

        async def scan_list(page):
            if page['url'] in visited:
                return
            visited.add(page['url'])
            soup = BeautifulSoup(page['html'], 'html.parser')
            next_url = None
            for element in soup.select('a[href]'):
                href = element.get('href')
                url = urljoin(page['url'], href)
                if urlsplit(url).scheme not in ('http', 'https'):
                    continue
                text = element.get_text()
                row = element.find_parent('tr')
                row_text = row.get_text() if row else ''
                context = text + ' ' + row_text
                if re.search(r'下一页|下页|next|›|»', text, re.I) and url != page['url']:
                    next_url = url
                    continue
                kind = detect_type(text) or detect_type(context)
                if not kind and re.search(r'\.pdf(?:[?#]|$)', url, re.I) and re.search(r'条款|现金价值|费率|说明书|产品说明', context):
                    failures.append({'url': page['url'], 'message': f'资料类型无法确定：{url}'})
                    continue
                matches = matching_products(row_text or text, products)
                if kind:
                    if row_text and not matches:
                        continue
                    candidate(page, text, href, kind, matches, page['url'] if len(matches) == 1 and looks_like_product_page(page['url']) else None, len(matches) > 1 and bool(re.search(r'共用|通用|适用于', context)))
                elif len(matches) == 1 and not url.lower().endswith('.pdf') and url not in visited:
                    product_pages[url] = matches[0]
            if next_url and next_url not in visited:
                try:
                    next_page = await self.gateway.fetch_page(next_url)
                    searched.append(next_page['url'])
                    await scan_list(next_page)
                except Exception as error:
                    failures.append({'url': next_url, 'message': str(error)})

        directory_labels = {'产品基本信息', '保险产品基本信息'}
        headings = BeautifulSoup(entry['html'], 'html.parser').select('title, h1, h2, h3')
        if configured_entry or any(normalize_text(heading.get_text()) in directory_labels for heading in headings):
            await scan_list(entry)
        else:
            urls = directory_links(entry, directory_labels)
            if not urls:
                for url in directory_links(entry, {'公开信息披露', '信息披露'}):
                    disclosure = await fetch_link(url)
                    if disclosure:
                        urls.extend(directory_links(disclosure, directory_labels))
            for url in dict.fromkeys(urls):
                page = await fetch_link(url)
                if page is not None:
                    await scan_list(page)
            if not urls:
                failures.append({'url': entry['url'], 'message': '未找到可确认的产品基本信息资料目录'})
        for url, product in list(product_pages.items()):
            try:
                page = await self.gateway.fetch_page(url)
            except Exception as error:
                failures.append({'url': url, 'message': str(error)})
                continue
            searched.append(page['url'])
            for element in BeautifulSoup(page['html'], 'html.parser').select('a[href]'):
                title = element.get_text()
                href = element['href']
                kind = detect_type(title)
                if not kind and urlsplit(href).path.lower().endswith('.pdf'):
                    kind = detect_type(element.parent.get_text())
                if kind:
                    candidate(page, title, href, kind, [product], page['url'] if looks_like_product_page(page['url']) else None)
        return {'candidates': candidates, 'searchedPages': searched, 'pageFailures': failures}


class _CompanyHtmlCatalog:
    """Expose the existing targeted HTML search as a bounded catalog.

    HTML links carry the scanner's explicit single-product, shared or unassigned
    evidence. This entry cannot enumerate the company's disclosed product rows.
    """

    def __init__(self, scanner, company, products):
        self.scanner, self.company, self.products = scanner, company, products

    def list_catalogs(self):
        url = self.company.get('documentEntryUrl') or self.company.get('officialSiteUrl')
        if not url:
            raise ValueError('公司未配置官网')
        return (CatalogEntry('product_documents', '产品基本信息', url, scoped=True),)

    async def read_page(self, query):
        result = await self.scanner.discover_documents(self.company, self.products)
        pages = tuple(result['searchedPages'])
        failures = tuple(CatalogFailure('html_search_failed', item['message'], url=item['url'])
                         for item in result['pageFailures'])
        return CatalogPage(CatalogSource(pages[0] if pages else query.entry.url, snapshot_kind='html'),
                           failures=failures, reported_pages=1, source_pages=pages,
                           scoped_candidates=tuple(result['candidates']))
