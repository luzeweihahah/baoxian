import asyncio
import hashlib
import json
import re
from base64 import b32encode
from copy import deepcopy
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import quote, urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .company_gateway import CompanyHttpError, CompanyHttpGateway
from .downloader import download_pdf

PROFILE_URL = 'https://www.aia.com.cn/zh-cn/gongkaixinxipilou/jibenxinxi/gongsigaikuang.jibenxinxi'
SOLVENCY_URL = 'https://www.aia.com.cn/zh-cn/gongkaixinxipilou/zhuanxiangxinxi/changfunengli'
CHINALIFE_SOLVENCY_URL = 'https://www.e-chinalife.com/tzzgx/tzzgx/dqbg/cfnljbzy/'
PERIOD = re.compile(r'([0-9]{4})\s*年?\s*第?\s*([1-4一二三四])\s*季\s*度')
QUARTERS = str.maketrans('一二三四', '1234')
PERIOD_ID = re.compile(r'[0-9]{4}-Q[1-4]')
REPORT_TITLE = re.compile(PERIOD.pattern + r'\s*偿付能力(?:季度)?报告摘要\s*(.*)')
CHINESE_DATE = re.compile(r'([0-9]{4})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日')
RATING_LABEL = r'风\s*险\s*综\s*合\s*评\s*级'
RATING = re.compile(PERIOD.pattern + rf'\s*{RATING_LABEL}\s*[(（]\s*IRR\s*[)）]\s*结果为\s*([A-Z]{{1,3}}\s*级)')
PAIRED_RATING = re.compile(PERIOD.pattern + r'[ \t]*及\s*([0-9]{4}\s*年?\s*)?第?\s*([1-4])\s*季\s*度'
                           + rf'\s*{RATING_LABEL}\s*结果\s*均为\s*([A-Z]{{1,3}}\s*级)')
RATIO_LABELS = {'coreSolvencyRatio': '核心偿付能力充足率', 'comprehensiveSolvencyRatio': '综合偿付能力充足率'}
AMOUNT = r'-?(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?'
OPERATING_LABELS = {'insuranceRevenue': '保险业务收入', 'netProfit': '净利润', 'totalAssets': '总资产',
                    'netAssets': '净资产', 'insuranceContractLiabilities': '保险合同负债'}


def _digest(body):
    return hashlib.sha256(body).hexdigest()


def _digest_filename(digest):
    # Encode the full hash with a compact alphabet safe on case-insensitive filesystems.
    return b32encode(bytes.fromhex(digest)).decode('ascii').rstrip('=').lower()


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode('utf-8')


def _write_file(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=path.parent, delete=False)
    scratch = Path(temporary.name)
    try:
        with temporary:
            temporary.write(body)
        scratch.replace(path)
    finally:
        scratch.unlink(missing_ok=True)


def _write_receipt(path, result):
    try:
        saved = json.loads(path.read_bytes())
        if isinstance(saved, dict):
            captured_at = saved.pop('capturedAt', None)
            if captured_at and saved == result:
                return {**result, 'capturedAt': captured_at}
    except (FileNotFoundError, ValueError):
        pass
    result = {**result, 'capturedAt': datetime.now(timezone.utc).isoformat()}
    _write_file(path, _json_bytes(result))
    return result


def _official_url(url):
    return _https_host(url, 'www.aia.com.cn')


def _https_host(url, host):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == 'https' and parts.netloc.lower() == host


def _listing_table(soup):
    for table in soup.find_all('table'):
        header = table.find('tr')
        if header and [cell.get_text(strip=True) for cell in header.find_all(['th', 'td'])] == ['公告', '更新日期']:
            return table
    return None


def _version(suffix):
    if not suffix:
        return 'original'
    if '更正' in suffix:
        return 'corrected'
    if '审计后' in suffix:
        return 'audited'
    return 'other'


def _listing_candidates(table, source, periods):
    candidates, issues = [], []
    for row_number, row in enumerate(table.find_all('tr')[1:], 1):
        cells = row.find_all('td', recursive=False)
        if not cells:
            continue
        title = cells[0].get_text(' ', strip=True)
        match = REPORT_TITLE.fullmatch(title)
        if not match:
            issues.append({'listingRow': row_number, 'title': title, 'reason': 'unrecognized_title'})
            continue
        year, quarter, suffix = match.groups()
        period = f'{year}-Q{quarter.translate(QUARTERS)}'
        if period not in periods:
            continue
        link = cells[0].find('a', href=True)
        disclosed_on = cells[1].get_text(strip=True) if len(cells) > 1 else ''
        try:
            url = urljoin(source['finalUrl'], link['href']) if link else ''
            disclosed_on = date.fromisoformat(disclosed_on).isoformat()
        except ValueError:
            url = ''
        if not _official_url(url) or not urlsplit(url).path.lower().endswith('.pdf') or not disclosed_on:
            issues.append({'listingRow': row_number, 'title': title, 'reportPeriod': period,
                           'reason': 'unusable_listing_row'})
            continue
        candidates.append({'kind': 'solvency', 'url': url, 'title': title, 'reportPeriod': period,
                           'version': _version(suffix), 'disclosedOn': disclosed_on,
                           'listingRow': row_number, 'disclosure': source})
    return candidates, issues


def _profile_rows(soup):
    rows = {}
    for label in ('公司名称', '注册资本', '成立时间'):
        label_node = soup.find('p', string=lambda text: text and text.strip() == label)
        group = label_node.find_parent(class_='cmp-flexbox') if label_node else None
        if group:
            values = [p.get_text(' ', strip=True) for p in group.find_all('p') if p != label_node]
            if values:
                rows[label] = (values, group.get('id'))
    return rows


def _profile_disclosure_date(soup):
    for paragraph in soup.find_all('p'):
        match = re.fullmatch(r'更新日期\s*[:：]\s*([0-9]{4}-[0-9]{2}-[0-9]{2})', paragraph.get_text(strip=True))
        if match:
            try:
                return date.fromisoformat(match[1]).isoformat()
            except ValueError:
                return None
    return None


def _profile_facts(body, candidate, source):
    rows = _profile_rows(BeautifulSoup(body.decode('utf-8'), 'html.parser'))
    facts = {}

    def record(field, value, raw, row, **details):
        facts[field] = {'value': value, 'rawValue': raw, **details,
                        'evidence': {**source, 'row': row, 'elementId': rows[row][1], 'disclosedOn': candidate['disclosedOn']}}

    if '公司名称' in rows:
        name = rows['公司名称'][0][0]
        record('legalName', re.split(r'[(（]', name, maxsplit=1)[0].strip(), name, '公司名称')
        url = urlsplit(source['finalUrl'])
        record('officialWebsite', f'{url.scheme}://{url.netloc}', source['finalUrl'], '公司名称')
    if '注册资本' in rows:
        raw = rows['注册资本'][0][0]
        capital = re.fullmatch(r'(人民币)\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*(亿元|亿|万元|万|元)', raw)
        if capital:
            record('registeredCapital', capital[2].replace(',', ''), raw, '注册资本', currency=capital[1], unit=capital[3])
    if '成立时间' in rows:
        dates = rows['成立时间'][0]
        legal_date = CHINESE_DATE.fullmatch(dates[0])
        if legal_date and (value := _iso_date(legal_date)):
            record('establishedOn', value, legal_date[0], '成立时间')
        predecessor = re.search(CHINESE_DATE.pattern + r'\s*[，,]\s*([^。；]+?)成立', ' '.join(dates[1:]))
        if predecessor and (value := _iso_date(predecessor)):
            record('predecessor', predecessor[4], predecessor[0], '成立时间')
            record('predecessorEstablishedOn', value, predecessor[0], '成立时间')
    required = ('legalName', 'officialWebsite', 'registeredCapital', 'establishedOn', 'predecessor', 'predecessorEstablishedOn')
    missing = [field for field in required if field not in facts]
    if candidate['disclosedOn'] is None:
        missing.append('disclosedOn')
    return facts, [{'field': field, 'reason': 'field_unresolved'} for field in missing]


def _iso_date(match):
    try:
        return date(*(int(value) for value in match.groups()[:3])).isoformat()
    except ValueError:
        return None


def _report_facts(body, candidate, source, company_name):
    report_period = candidate['reportPeriod']
    evidence = {**source, 'reportPeriod': report_period, 'version': candidate['version'],
                'disclosedOn': candidate['disclosedOn']}
    facts = {}
    reader = PdfReader(BytesIO(body))
    cover = reader.pages[0].extract_text() if reader.pages else ''
    match = PERIOD.search(cover)
    if ('偿付能力报告摘要' not in cover.replace(' ', '') or company_name not in cover
            or not match or f'{match[1]}-Q{match[2].translate(QUARTERS)}' != report_period):
        return facts, [{'reason': 'unconfirmed_report_identity', 'page': 1}]

    for page_number, page in enumerate(reader.pages[1:], 2):
        page_text = page.extract_text()
        if '偿付能力充足率指标' in page_text:
            facts.update(_ratios(page_text, evidence, page_number))
        if '主要经营指标' in page_text:
            facts.update(_operating_metrics(page_text, evidence, page_number))
        shareholders = _shareholder_facts(page_text, report_period, page_number)
        if shareholders:
            facts.setdefault('shareholders', []).extend(shareholders)
        ratings = _ratings(page_text, evidence, page_number)
        if ratings:
            facts.setdefault('riskRatings', []).extend(ratings)
    issues = [{'field': field, 'reason': 'field_unresolved'} for field in (*RATIO_LABELS, *OPERATING_LABELS) if field not in facts]
    if len({fact['period'] for fact in facts.get('riskRatings', ())}) != 2:
        issues.append({'field': 'riskRatings', 'reason': 'incomplete_rating_disclosure'})
    return facts, issues


def _ratios(text, evidence, page):
    section = re.split(r'\s*[(（]\s*二\s*[)）]', text.split('偿付能力充足率指标', 1)[1], maxsplit=1)[0]
    header = re.search(r'项目\s+本季度数\s+上季度数\s+(?:基本情景下\s*的\s*)?下季度\s*预测数', section)
    if not header:
        return {}
    section = section[header.end():]
    rows = [line.split() for line in section.splitlines()]
    facts = {}
    for field, label in RATIO_LABELS.items():
        matching = [row[-4:] for row in rows if len(row) in (4, 5) and row[-4] == label]
        if len(matching) != 1:
            continue
        raw = matching[0][1]
        if re.fullmatch(r'[+-]?[0-9]+(?:\.[0-9]+)?[%％]', raw):
            facts[field] = {'period': evidence['reportPeriod'], 'value': raw[:-1], 'rawValue': raw, 'unit': raw[-1],
                            'evidence': {**evidence, 'page': page, 'row': label, 'column': '本季度数'}}
    return facts


def _operating_metrics(text, evidence, page):
    section = text.split('主要经营指标', 1)[1]
    unit = r'(?:人民币)?(?:百万元|万元|元)'
    header = re.search(rf'(?:单位\s*[:：�]\s*({unit})\s*\n\s*)?'
                       r'指标名称\s+本季度数\s+本年(?:度)?累计数[^\S\n]*\n', section)
    if not header:
        return {}
    rows = re.split(r'\n\s*(?:注\s*[:：�]|[（(]\s*四\s*[）)]\s*近三年)', section[header.end():], maxsplit=1)[0]
    facts = {}
    for field, label in OPERATING_LABELS.items():
        label_pattern = r'\s*'.join(label)
        matches = re.findall(rf'^\s*(?:[（(][一二三四五][）)]\s*)?{label_pattern}(?:[（(]({unit})[）)])?\s+({AMOUNT})\s+({AMOUNT})[^\S\n]*$',
                             rows, re.MULTILINE)
        if len(matches) != 1:
            continue
        row_unit, quarter, cumulative = matches[0]
        if not (unit_value := row_unit or header[1]):
            continue
        cells = [('quarter', '本季度数', quarter), ('year_to_date', '本年度累计数', cumulative)]
        if field in ('totalAssets', 'netAssets', 'insuranceContractLiabilities'):
            if quarter != cumulative:
                continue
            cells = [('period_end', '本季度数', quarter)]
        facts[field] = [{'period': evidence['reportPeriod'], 'basis': basis, 'value': raw.replace(',', ''),
                         'rawValue': raw, 'unit': unit_value,
                         'evidence': {**evidence, 'page': page, 'row': label, 'column': column}}
                        for basis, column, raw in cells]
    return facts


def _shareholder_facts(text, period, page):
    if not re.search(r'报告期末所有股东的持股情况', text):
        return []
    section = re.split(r'股东关联方关系|董事、监事和高级管理人员', text.split('股东名称', 1)[-1], maxsplit=1)[0]
    header = re.search(r'(?:期|年)末持股比例[^\n]*\n', section)
    if not header:
        return []
    section = section[header.end():]
    pattern = rf'(?m)^((?:[一-龥][一-龥 \t]+\n)?[一-龥 \t]+)\s+(?:国有|外资|境内法人|境外法人)\s+(?:{AMOUNT}|[-–—])\s+{AMOUNT}\s+({AMOUNT})[%％]\s+(?:{AMOUNT}|[-–—])[^\S\n]*$'
    period_end = ('03-31', '06-30', '09-30', '12-31')[int(period[-1]) - 1]
    return [dict(kind='shareholding', locator=f'第{page}页 报告期末所有股东的持股情况：{match[0].strip()}',
                 observedOn=f'{period[:4]}-{period_end}', value=dict(holder=''.join(match[1].split()),
                 percent=match[2].replace(',', ''), scope='direct'))
            for match in re.finditer(pattern, section)]


def _ratings(text, evidence, page):
    for label in ('最近两次风险综合评级结果', '公司风险综合评级信息'):
        if label in text:
            break
    else:
        return []
    section = re.split(r'\s*[(（]\s*二\s*[)）]', text.split(label, 1)[1], maxsplit=1)[0]
    observations = [(m[1], m[2], m[3], m[0]) for m in RATING.finditer(section)]
    for match in PAIRED_RATING.finditer(section):
        second_year = match[3][:4] if match[3] else match[1]
        observations.extend([(match[1], match[2], match[5], match[0]), (second_year, match[4], match[5], match[0])])
    return [{'period': f'{year}-Q{quarter.translate(QUARTERS)}', 'value': raw.removesuffix('级').strip(), 'rawValue': raw, 'unit': '级',
             'evidence': {**evidence, 'page': page, 'row': label, 'excerpt': ' '.join(excerpt.split())}}
            for year, quarter, raw, excerpt in observations]


class _OfficialCompanyDisclosures:
    """A task-scoped source of official company disclosures."""

    def __init__(self, company_id: int, *, gateway: CompanyHttpGateway, output_dir: str | Path):
        if type(company_id) is not int or company_id <= 0:
            raise ValueError('company_id must be a positive local company ID')
        self.company_id = company_id
        self.gateway = gateway
        self.output_dir = Path(output_dir)
        self._candidates = {}

    async def discover(self, *, kind: str, periods: list[str] | tuple[str, ...] = ()) -> dict:
        if kind not in self.sources:
            raise ValueError('unsupported company disclosure kind')
        if (not isinstance(periods, (list, tuple)) or len(periods) > 8
                or any(not isinstance(p, str) or not PERIOD_ID.fullmatch(p) for p in periods)
                or bool(periods) != (kind == 'solvency')):
            raise ValueError('solvency requires 1–8 YYYY-Qn periods and profile takes none')
        periods = list(dict.fromkeys(periods))
        url = self.sources[kind]
        result = {'companyId': self.company_id, 'kind': kind, 'periods': periods, 'requestedUrl': url,
                  'status': 'query_failed', 'source': None, 'candidates': [], 'unmatchedPeriods': [], 'issues': []}
        try:
            page = await self.gateway.fetch_page(url)
        except CompanyHttpError as error:
            result['issues'] = [{'reason': 'http', 'httpStatus': error.status, 'message': str(error)}]
        except (httpx.RequestError, TimeoutError) as error:
            result['issues'] = [{'reason': 'request_failed', 'message': str(error)}]
        else:
            await asyncio.to_thread(self._discover_page, page, result)
            if kind == 'solvency' and result['status'] in {'searched', 'partial'}:
                await self._discover_more(page, result)
        receipt_id = _digest(_json_bytes(result))
        result = await self._write_result(result, f'd/{_digest_filename(receipt_id)}.json')
        self._candidates.update({candidate['candidateId']: deepcopy(candidate) for candidate in result['candidates']})
        return result

    async def _discover_more(self, page, result):
        pass

    def _discover_page(self, page, result):
        url, final_url = result['requestedUrl'], page['url']
        if not self.official_url(final_url):
            result['issues'] = [{'reason': 'unexpected_source_url', 'url': final_url}]
            return
        body = page['html'].encode('utf-8')
        source = self._save_source(body, url, final_url, 'html')
        result['source'] = source
        soup = BeautifulSoup(page['html'], 'html.parser')
        if result['kind'] == 'solvency':
            listings = self._solvency_candidates(soup, source, result)
            if listings is None:
                return
            candidates, issues = listings
            if not issues:
                matched = {candidate['reportPeriod'] for candidate in candidates}
                result['unmatchedPeriods'] = [period for period in result['periods'] if period not in matched]
        else:
            if not soup.find('p', string=lambda text: text and text.strip() == '公司名称'):
                result['issues'] = [{'reason': 'missing_profile_fields'}]
                return
            candidates = [{'kind': 'profile', 'url': final_url, 'title': '公司概况', 'disclosure': source,
                           'disclosedOn': _profile_disclosure_date(soup)}]
            issues = []
        for candidate in candidates:
            candidate['candidateId'] = _digest(_json_bytes(candidate))
        result.update(status='partial' if issues else 'searched', candidates=candidates, issues=issues)

    def _save_source(self, body, url, final_url, suffix):
        sha256 = _digest(body)
        relative_path = f's/{_digest_filename(sha256)}.{suffix}'
        path = self.output_dir / relative_path
        if not path.exists() or _digest(path.read_bytes()) != sha256:
            _write_file(path, body)
        return {'url': url, 'finalUrl': final_url, 'sha256': sha256, 'path': relative_path, 'sizeBytes': len(body)}

    async def _write_result(self, result, relative_path):
        result['resultPath'] = relative_path
        return await asyncio.to_thread(_write_receipt, self.output_dir / relative_path, result)

    async def acquire(self, candidate_id: str) -> dict:
        if not isinstance(candidate_id, str) or candidate_id not in self._candidates:
            raise ValueError('candidate_id must come from discovery in this task')
        candidate = deepcopy(self._candidates[candidate_id])
        result = {'companyId': self.company_id, 'candidate': candidate, 'status': 'acquisition_failed',
                  'original': None, 'facts': {}, 'issues': []}
        if candidate['kind'] == 'profile':
            await asyncio.to_thread(self._acquire_profile, candidate, result)
        else:
            await self._acquire_report(candidate, result)
        receipt_id = _digest(_json_bytes(result))
        return await self._write_result(result, f'a/{_digest_filename(receipt_id)}.json')

    def _acquire_profile(self, candidate, result):
        source = candidate['disclosure']
        try:
            body = (self.output_dir / source['path']).read_bytes()
        except OSError as error:
            result['issues'] = [{'reason': 'source_unreadable', 'message': str(error)}]
            return
        if _digest(body) != source['sha256']:
            result['issues'] = [{'reason': 'source_hash_mismatch'}]
            return
        facts, issues = _profile_facts(body, candidate, source)
        result.update(status='partial' if issues else 'acquired', original=source, facts=facts, issues=issues)

    async def _acquire_report(self, candidate, result):
        url = candidate['url']
        settings = await asyncio.to_thread(self.gateway.settings)
        await self.gateway.wait_for_domain(urlsplit(url).netloc, settings['domainIntervalMs'])
        download = await download_pdf(url, client=self.gateway.client, timeout_ms=settings['requestTimeoutMs'])
        if not download['ok']:
            result['issues'] = [{'reason': download['reason'], 'message': download['message']}]
            return
        final_url = download['finalUrl']
        if not self.official_url(final_url):
            result['issues'] = [{'reason': 'unexpected_source_url', 'url': final_url}]
            return
        await asyncio.to_thread(self._read_report, download['body'], final_url, candidate, result)

    def _read_report(self, body, final_url, candidate, result):
        source = self._save_source(body, candidate['url'], final_url, 'pdf')
        try:
            facts, issues = _report_facts(body, candidate, source, self.company_name)
        except (PdfReadError, KeyError, ValueError, NotImplementedError) as error:
            facts, issues = {}, [{'reason': 'report_unreadable', 'message': str(error)}]
        result.update(status='partial' if issues else 'acquired', original=source, facts=facts, issues=issues)


class AiaCompanyDisclosures(_OfficialCompanyDisclosures):
    company_name = '友邦人寿保险有限公司'
    sources = {'profile': PROFILE_URL, 'solvency': SOLVENCY_URL}
    official_url = staticmethod(_official_url)

    def _solvency_candidates(self, soup, source, result):
        table = _listing_table(soup)
        if table is None:
            result['issues'] = [{'reason': 'missing_disclosure_table'}]
            return None
        return _listing_candidates(table, source, result['periods'])


class ChinaLifeCompanyDisclosures(_OfficialCompanyDisclosures):
    """China Life's public solvency landing page, article and linked PDF."""

    company_name = '中国人寿保险股份有限公司'
    sources = {'solvency': CHINALIFE_SOLVENCY_URL}

    @staticmethod
    def official_url(url):
        return _https_host(url, 'www.e-chinalife.com')

    def _solvency_candidates(self, soup, source, result):
        section = china_listing(soup.find_all('script', string=True), source['finalUrl'])
        if section is None:
            result['issues'] = [{'reason': 'missing_disclosure_list'}]
            return None
        rows = section['catalogList']
        result['listingScope'] = {'page': 1, 'observedRows': len(rows), 'failedPages': []}
        return self._listing_rows(rows, source, result['periods'])

    async def _discover_more(self, page, result):
        section = china_listing(BeautifulSoup(page['html'], 'html.parser').find_all('script', string=True), page['url'])
        listing = result['listingScope']
        if section.get('getListUrl'):
            try:
                async for number, response, rows, total in china_listing_pages(self.gateway, page['url'], section):
                    listing['declaredTotal'] = total
                    listing['page'] = number
                    listing['observedRows'] += len(rows)
                    source = await asyncio.to_thread(self._save_source, response['html'].encode('utf-8'),
                                                     response['url'], response['url'], 'json')
                    source['page'] = number
                    candidates, issues = self._listing_rows(rows, source, result['periods'])
                    for candidate in candidates:
                        candidate['candidateId'] = _digest(_json_bytes(candidate))
                    result['candidates'].extend(candidates)
                    result['issues'].extend(issues)
            except (CompanyHttpError, httpx.RequestError, TimeoutError, ValueError) as error:
                listing['failedPages'].append(listing['page'] + 1)
                result['issues'].append({'reason': 'disclosure_pagination_incomplete', 'message': str(error)})
        matched = {candidate['reportPeriod'] for candidate in result['candidates']}
        result['unmatchedPeriods'] = [period for period in result['periods'] if period not in matched]
        result['status'] = 'partial' if result['issues'] else 'searched'

    def _listing_rows(self, rows, source, periods):
        candidates, issues = [], []
        for number, row in enumerate(rows, 1):
            title = row.get('title', '') if isinstance(row, dict) else ''
            match = REPORT_TITLE.fullmatch(title) if isinstance(title, str) else None
            if not match:
                issues.append({'reason': 'unrecognized_title', 'listingRow': number, 'title': title})
                continue
            year, quarter, suffix = match.groups()
            period = f'{year}-Q{quarter.translate(QUARTERS)}'
            if period not in periods:
                continue
            try:
                url = urljoin(source['finalUrl'], row['url'])
                disclosed_on = date.fromisoformat(row['date']).isoformat()
            except (KeyError, ValueError, TypeError):
                url = ''
            if not self.official_url(url) or not urlsplit(url).path.lower().endswith(('.shtml', '.pdf')):
                issues.append({'reason': 'unusable_listing_row', 'listingRow': number, 'reportPeriod': period})
                continue
            candidates.append({'kind': 'solvency', 'url': url, 'title': title, 'reportPeriod': period,
                               'version': _version(suffix), 'disclosedOn': disclosed_on, 'listingRow': number,
                               'disclosure': source})
        return candidates, issues

    async def _acquire_report(self, candidate, result):
        article_url = candidate['url']
        if not urlsplit(article_url).path.lower().endswith('.shtml'):
            return await super()._acquire_report(candidate, result)
        try:
            page = await self.gateway.fetch_page(article_url)
        except (CompanyHttpError, httpx.RequestError, TimeoutError) as error:
            result['issues'] = [{'reason': 'report_article_unavailable', 'message': str(error)}]
            return
        if not self.official_url(page['url']):
            result['issues'] = [{'reason': 'unexpected_source_url', 'url': page['url']}]
            return
        result['article'] = await asyncio.to_thread(self._save_source, page['html'].encode('utf-8'),
                                                    article_url, page['url'], 'html')
        try:
            pdf_url = china_pdf_url(page)
        except ValueError as error:
            result['issues'] = [{'reason': str(error)}]
            return
        await super()._acquire_report({**candidate, 'url': pdf_url}, result)


def china_listing(scripts, final_url):
    for script in scripts:
        start = re.search(r'\.secondPage\(\s*\{\s*data\s*:\s*\{\s*"obj"\s*:\s*', script.string)
        if not start:
            continue
        try:
            sections, offset = json.JSONDecoder().raw_decode(script.string[start.end():])
        except ValueError:
            continue
        if not isinstance(sections, list):
            continue
        selected = [entry for entry in sections if isinstance(entry, dict) and entry.get('active') is True
                    and isinstance(entry.get('url'), str) and urljoin(final_url, entry['url']) == final_url
                    and isinstance(entry.get('catalogList'), list)]
        if len(selected) == 1:
            page_size = re.match(r'\s*,\s*"currentPage"\s*:\s*1\s*,\s*"pageSize"\s*:\s*(\d+)',
                                 script.string[start.end() + offset:])
            return {**selected[0], 'pageSize': int(page_size[1]) if page_size else None}
    return None


async def china_listing_pages(gateway, final_url, section):
    endpoint = urljoin(final_url, section['getListUrl'])
    size, total = section['pageSize'], int(section['total'])
    if (not _https_host(endpoint, 'www.e-chinalife.com') or not size or total < len(section['catalogList'])
            or len(section['catalogList']) != min(size, total)):
        raise ValueError('unconfirmed_disclosure_pagination')
    for number in range(2, (total + size - 1) // size + 1):
        response = await gateway.fetch_page(endpoint, {'method': 'POST', 'followRedirects': False,
            'headers': {'content-type': 'application/x-www-form-urlencoded', 'referer': final_url},
            'body': urlencode({'currentPage': number, 'pageSize': size})})
        if not _https_host(response['url'], 'www.e-chinalife.com'):
            raise ValueError('unconfirmed_disclosure_pagination_host')
        selected = [row for row in json.loads(response['html']) if isinstance(row, dict) and row.get('active') is True]
        if len(selected) != 1 or str(selected[0].get('total')) != str(total):
            raise ValueError('disclosure_total_changed')
        rows = selected[0].get('catalogList')
        if not isinstance(rows, list) or len(rows) != min(size, total - (number - 1) * size):
            raise ValueError('disclosure_page_count_mismatch')
        yield number, response, rows, total


def china_pdf_url(page):
    soup = BeautifulSoup(page['html'], 'html.parser')
    paths = re.findall(r"window\.location(?:\.href)?\s*=\s*[\"']([^\"']+\.pdf)[\"']", page['html'], re.I)
    if not paths:
        paths = [anchor['href'] for anchor in soup.select('a[href]')]
    urls = {quote(urljoin(page['url'], path), safe=':/%') for path in paths
            if urlsplit(path).path.lower().endswith('.pdf')}
    if len(urls) != 1 or not _https_host(next(iter(urls)), 'www.e-chinalife.com'):
        raise ValueError('report_pdf_unconfirmed')
    return urls.pop()


class AXACompanyDisclosures(_OfficialCompanyDisclosures):
    company_name = '工银安盛人寿保险有限公司'
    sources = {'solvency': 'https://www.icbc-axa.com/public/special_infor_temp/special_infor_3/mobile/publicList.jsp'}

    @staticmethod
    def official_url(url):
        return _https_host(url, 'www.icbc-axa.com')

    def _solvency_candidates(self, soup, source, result):
        blocks = soup.select('.publicList-block a[href]')
        if not blocks:
            result['issues'] = [{'reason': 'missing_disclosure_list'}]
            return None
        candidates, issues = [], []
        for row, anchor in enumerate(blocks, 1):
            labels = [item.get_text(' ', strip=True) for item in anchor.find_all('p')]
            if len(labels) != 2 or not labels[0].startswith(self.company_name):
                continue
            match = REPORT_TITLE.fullmatch(labels[0].removeprefix(self.company_name))
            if not match:
                continue
            period = f'{match[1]}-Q{match[2].translate(QUARTERS)}'
            if period not in result['periods']:
                continue
            url = urljoin(source['finalUrl'], anchor['href'])
            try:
                day = date.fromisoformat(labels[1]).isoformat()
            except ValueError:
                day = None
            if not day or not self.official_url(url) or not urlsplit(url).path.lower().endswith('.pdf'):
                issues.append({'reason': 'unusable_listing_row', 'reportPeriod': period, 'listingRow': row})
                continue
            candidates.append({'kind': 'solvency', 'url': url, 'title': labels[0], 'reportPeriod': period,
                               'version': _version(match[3]), 'disclosedOn': day, 'listingRow': row,
                               'disclosure': source})
        return candidates, issues
