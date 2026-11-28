import asyncio
import hashlib
import json
import re
from base64 import b32encode
from copy import deepcopy
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .company_gateway import CompanyHttpError, CompanyHttpGateway
from .downloader import download_pdf

PROFILE_URL = 'https://www.aia.com.cn/zh-cn/gongkaixinxipilou/jibenxinxi/gongsigaikuang.jibenxinxi'
SOLVENCY_URL = 'https://www.aia.com.cn/zh-cn/gongkaixinxipilou/zhuanxiangxinxi/changfunengli'
PERIOD = re.compile(r'([0-9]{4})\s*年?\s*第?\s*([1-4])\s*季度')
PERIOD_ID = re.compile(r'[0-9]{4}-Q[1-4]')
REPORT_TITLE = re.compile(PERIOD.pattern + r'\s*偿付能力(?:季度)?报告摘要\s*(.*)')
CHINESE_DATE = re.compile(r'([0-9]{4})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日')
RATING = re.compile(PERIOD.pattern + r'\s*风险综合评级\s*[(（]\s*IRR\s*[)）]\s*结果为\s*([A-Z]{1,3}\s*级)')
RATIO_LABELS = {'coreSolvencyRatio': '核心偿付能力充足率', 'comprehensiveSolvencyRatio': '综合偿付能力充足率'}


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


def _official_url(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == 'https' and parts.netloc.lower() == 'www.aia.com.cn'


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
        period = f'{year}-Q{quarter}'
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


def _report_facts(body, candidate, source):
    report_period = candidate['reportPeriod']
    evidence = {**source, 'reportPeriod': report_period, 'version': candidate['version'],
                'disclosedOn': candidate['disclosedOn']}
    facts = {}
    reader = PdfReader(BytesIO(body))
    cover = reader.pages[0].extract_text() if reader.pages else ''
    match = PERIOD.search(cover)
    if ('友邦人寿保险有限公司' not in cover or not match or f'{match[1]}-Q{match[2]}' != report_period):
        return facts, [{'reason': 'unconfirmed_report_identity', 'page': 1}]

    for page_number, page in enumerate(reader.pages[1:], 2):
        page_text = page.extract_text()
        if '偿付能力充足率指标' in page_text:
            facts.update(_ratios(page_text, evidence, page_number))
        if '最近两次风险综合评级结果' in page_text:
            ratings = _ratings(page_text, evidence, page_number)
            if ratings:
                facts.setdefault('riskRatings', []).extend(ratings)
        if all(field in facts for field in RATIO_LABELS) and len(facts.get('riskRatings', ())) == 2:
            break
    issues = [{'field': field, 'reason': 'field_unresolved'} for field in RATIO_LABELS if field not in facts]
    if len({fact['period'] for fact in facts.get('riskRatings', ())}) != 2:
        issues.append({'field': 'riskRatings', 'reason': 'incomplete_rating_disclosure'})
    return facts, issues


def _ratios(text, evidence, page):
    section = re.split(r'\s*[(（]二[)）]', text.split('偿付能力充足率指标', 1)[1], maxsplit=1)[0]
    rows = [line.split() for line in section.splitlines()]
    header = ['项目', '本季度数', '上季度数', '下季度预测数']
    if header not in rows:
        return {}
    rows = rows[rows.index(header) + 1:]
    facts = {}
    for field, label in RATIO_LABELS.items():
        matching = [row for row in rows if len(row) == len(header) and row[0] == label]
        if len(matching) != 1:
            continue
        raw = matching[0][1]
        if re.fullmatch(r'[+-]?[0-9]+(?:\.[0-9]+)?[%％]', raw):
            facts[field] = {'period': evidence['reportPeriod'], 'value': raw[:-1], 'rawValue': raw, 'unit': raw[-1],
                            'evidence': {**evidence, 'page': page, 'row': label, 'column': header[1]}}
    return facts


def _ratings(text, evidence, page):
    label = '最近两次风险综合评级结果'
    section = re.split(r'\s*[(（]二[)）]', text.split(label, 1)[1], maxsplit=1)[0]
    return [{'period': f'{match[1]}-Q{match[2]}', 'value': match[3].removesuffix('级').strip(),
             'rawValue': match[3], 'unit': '级',
             'evidence': {**evidence, 'page': page, 'row': label, 'excerpt': ' '.join(match[0].split())}}
            for match in RATING.finditer(section)]


class AiaCompanyDisclosures:
    """A task-scoped source of official AIA company disclosures."""

    def __init__(self, company_id: int, *, gateway: CompanyHttpGateway, output_dir: str | Path):
        if type(company_id) is not int or company_id <= 0:
            raise ValueError('company_id must be a positive local AIA company ID')
        self.company_id = company_id
        self.gateway = gateway
        self.output_dir = Path(output_dir)
        self._candidates = {}

    async def discover(self, *, kind: str, periods: list[str] | tuple[str, ...] = ()) -> dict:
        if kind not in ('profile', 'solvency'):
            raise ValueError('kind must be profile or solvency')
        if (not isinstance(periods, (list, tuple)) or len(periods) > 8
                or any(not isinstance(p, str) or not PERIOD_ID.fullmatch(p) for p in periods)
                or bool(periods) != (kind == 'solvency')):
            raise ValueError('solvency requires 1–8 YYYY-Qn periods and profile takes none')
        periods = list(dict.fromkeys(periods))
        url = PROFILE_URL if kind == 'profile' else SOLVENCY_URL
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
        receipt_id = _digest(_json_bytes(result))
        result = await self._write_result(result, f'd/{_digest_filename(receipt_id)}.json')
        self._candidates.update({candidate['candidateId']: deepcopy(candidate) for candidate in result['candidates']})
        return result

    def _discover_page(self, page, result):
        url, final_url = result['requestedUrl'], page['url']
        if not _official_url(final_url):
            result['issues'] = [{'reason': 'unexpected_source_url', 'url': final_url}]
            return
        body = page['html'].encode('utf-8')
        source = self._save_source(body, url, final_url, 'html')
        result['source'] = source
        soup = BeautifulSoup(page['html'], 'html.parser')
        if result['kind'] == 'solvency':
            table = _listing_table(soup)
            if table is None:
                result['issues'] = [{'reason': 'missing_disclosure_table'}]
                return
            candidates, issues = _listing_candidates(table, source, result['periods'])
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
        await asyncio.to_thread(_write_file, self.output_dir / relative_path, _json_bytes(result))
        return result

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
        if not _official_url(final_url):
            result['issues'] = [{'reason': 'unexpected_source_url', 'url': final_url}]
            return
        await asyncio.to_thread(self._read_report, download['body'], final_url, candidate, result)

    def _read_report(self, body, final_url, candidate, result):
        source = self._save_source(body, candidate['url'], final_url, 'pdf')
        try:
            facts, issues = _report_facts(body, candidate, source)
        except (PdfReadError, KeyError, ValueError, NotImplementedError) as error:
            facts, issues = {}, [{'reason': 'report_unreadable', 'message': str(error)}]
        result.update(status='partial' if issues else 'acquired', original=source, facts=facts, issues=issues)
