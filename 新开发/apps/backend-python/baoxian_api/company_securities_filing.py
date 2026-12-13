"""Read explicitly supplied securities filings with separate financial statement scopes."""

from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import re

from pypdf import PdfReader

from .company_disclosures import AMOUNT, PERIOD_ID


QUARTER_NAMES = {'一': '1', '二': '2', '三': '3', '四': '4'}
TITLE = re.compile(
    r'([0-9]{4})\s*年?\s*(?:第?\s*([一二三四1-4])\s*季度报告|((?:半)?年度(?:信息披露)?报告|中期报告|年报))'
)
REVERSED_TITLE = re.compile(r'((?:半)?年度(?:信息披露)?报告|中期报告|年报)\s*([0-9]{4})')
SCOPES = ('consolidated_group', 'reporting_company')
COLUMN_LABELS = ('本集团', '本公司')
MONEY = rf'(?:\({AMOUNT}\)|{AMOUNT})'
COLUMNS = re.compile(r'^本集团\s+本集团\s+本公司\s+本公司\s*$', re.MULTILINE)
UNIT = re.compile(r'(?:金额单位为|单位\s*[:：])\s*(人民币(?:百万元|万元|元))')
SUMMARY_COLUMNS = re.compile(
    r'项目\s+年初至\s*报告期末\s*[（(]1-(\d+)\s*月[）)]\s*年初至报告期末\s*比上年同期\s*增减变动幅度'
    r'\s*本报告期\s*[（(](\d+)-(\d+)\s*月[）)]\s*本报告期\s*比上年同期\s*增减变动幅度'
)
PARENT_PROFIT = '归属于母公司股东的净利润'
STATEMENT_ROWS = {
    'totalAssets': '资产总计', 'netAssets': '股东权益合计', 'insuranceContractLiabilities': '保险合同负债',
    'operatingRevenue': '营业收入', 'insuranceServiceRevenue': '保险服务收入', 'netProfit': '净利润',
}
BALANCE_FIELDS = ('totalAssets', 'netAssets', 'insuranceContractLiabilities')
PROFIT_FIELDS = ('operatingRevenue', 'insuranceServiceRevenue', 'netProfit')


def filing_period(match):
    quarter = match[2]
    return f'{match[1]}-Q' + (QUARTER_NAMES.get(quarter, quarter) if quarter else
                            '2' if match[3] in {'半年度报告', '中期报告'} else '4')


def _fact(original, period, unit, page, basis, scope, label, column, raw):
    value = raw.replace(',', '')
    if value.startswith('('):
        value = '-' + value[1:-1]
    return {'period': period, 'basis': basis, 'subject_scope': scope, 'currency': 'CNY', 'unit': unit,
            'value': value, 'rawValue': raw, 'evidence': {**original, 'page': page, 'row': label, 'column': column}}


def _statement_facts(text, page, period, original, year, month, day):
    unit = UNIT.search(text)
    header = COLUMNS.search(text)
    if not unit:
        return {}
    if not header:
        return _split_statement(text, page, period, original, year, month, day, unit[1])
    if re.search(rf'{year}\s*年\s*{month}\s*月\s*{day}\s*日\s*资产负债表', text[:header.start()]):
        fields, basis, span = BALANCE_FIELDS, 'period_end', f'{year}年{month}月{day}日'
    elif ('利润表' in text[:header.start()] and
          re.search(rf'{year}\s*年\s*1-{month}\s*月', text[:header.start()])):
        fields, basis, span = PROFIT_FIELDS, 'year_to_date', f'{year}年1-{month}月'
    else:
        return {}
    facts = {}
    section = text[header.end():]
    for field in fields:
        label = STATEMENT_ROWS[field]
        rows = re.findall(rf'^(?:[一二三四五]、)?{label}\s+({MONEY})\s+{MONEY}\s+({MONEY})\s+{MONEY}[^\S\n]*$',
                          section, re.MULTILINE)
        if len(rows) == 1:
            facts[field] = [_fact(original, period, unit[1], page, basis, scope, label, f'{column} {span}', raw)
                            for scope, column, raw in zip(SCOPES, COLUMN_LABELS, rows[0])]
    if basis == 'year_to_date':
        parent = re.findall(rf'^{PARENT_PROFIT}\s+({MONEY})\s+{MONEY}[^\S\n]*\n\s*少数股东损益',
                            section, re.MULTILINE)
        if len(parent) == 1:
            facts['netProfitAttributableToParent'] = [
                _fact(original, period, unit[1], page, basis, SCOPES[0], PARENT_PROFIT, f'本集团 {span}', parent[0])
            ]
    return facts


def _split_statement(text, page, period, original, year, month, day, unit):
    heading = re.search(r'(?m)^([^\S\n]*(?:截至)?[0-9年月日止个期间度半年 \t]*)'
                        r'(合并|母公司|公司)(资产负债表|利润表)(?:[（(]续[）)])?[^\S\n]*$', text)
    if not heading:
        return {}
    scope = 'consolidated_group' if heading[2] == '合并' else 'reporting_company'
    section = text[heading.start():]
    if heading[3] == '资产负债表':
        if not re.search(rf'{year}\s*年\s*{month}\s*月\s*{day}\s*日', section):
            return {}
        basis, fields = 'period_end', BALANCE_FIELDS
    else:
        if not (re.search(rf'{year}\s*年\s*(?:0?1\s*[-—－至]\s*{month}\s*月|度|半年度)', section)
                or re.search(rf'{year}\s*年\s*{month}\s*月\s*{day}\s*日\s*止\s*{month}\s*个?月', section)):
            return {}
        basis, fields = 'year_to_date', PROFIT_FIELDS
    labels = {field: STATEMENT_ROWS[field] for field in fields}
    if basis == 'year_to_date' and scope == 'consolidated_group':
        labels['netProfitAttributableToParent'] = PARENT_PROFIT
    facts = {}
    for field, label in labels.items():
        rows = re.findall(rf'^\s*(?:[一二三四五][^\S\n]*、)?{label}[^\S\n]+(?:[0-9]+[^\S\n]+)?({MONEY})[^\S\n]+{MONEY}[^\S\n]*$',
                          section, re.MULTILINE)
        if len(rows) == 1:
            facts[field] = [_fact(original, period, unit, page, basis, scope, label, heading[0].strip(), rows[0])]
    return facts


def _summary_facts(text, page, period, original, month):
    unit = re.search(r'单位\s*[:：]\s*(人民币(?:百万元|万元|元))', text)
    if not unit:
        return {}
    if month in (6, 12) and re.search(r'(?m)^\s*财务摘要\s*$', text):
        year = int(period[:4])
        months = r'\s*1\s*[-—－至]\s*6\s*月' if month == 6 else ''
        header = re.search(rf'{year}\s*年{months}\s*{year - 1}\s*年{months}', text)
        if header:
            part = text[header.end():]
            rows = re.findall(rf'(?m)^\s*{PARENT_PROFIT}[^\S\n]+({MONEY})[^\S\n]+{MONEY}[^\n]*$', part)
            if len(rows) == 1:
                return {'netProfitAttributableToParent': [
                    _fact(original, period, unit[1], page, 'year_to_date', SCOPES[0],
                          PARENT_PROFIT, f'{year}年' + ('1-6月' if month == 6 else '度'), rows[0]),
                ]}
    if '主要会计数据和财务指标' not in text:
        return {}
    header = SUMMARY_COLUMNS.search(text)
    if not header or tuple(map(int, header.groups())) != (month, month - 2, month):
        return {}
    rows = re.findall(rf'^{PARENT_PROFIT}\s+({MONEY})\s+\S+\s+({MONEY})\s+\S+[^\S\n]*$',
                      text[header.end():].split('非经常性损益项目和金额', 1)[0], re.MULTILINE)
    if len(rows) != 1:
        return {}
    return {'netProfitAttributableToParent': [
        _fact(original, period, unit[1], page, basis, SCOPES[0], PARENT_PROFIT, column, raw)
        for basis, column, raw in zip(
            ('year_to_date', 'quarter'), (f'年初至报告期末（1-{month}月）', f'本报告期（{month - 2}-{month}月）'), rows[0])
    ]}


def read_securities_filing(company, period, original, body):
    """Read an issuer-retained PDF after verifying its digest and cover identity."""
    if not PERIOD_ID.fullmatch(period):
        raise ValueError('expected YYYY-Qn')
    if sha256(body).hexdigest() != original['sha256']:
        raise ValueError('securities filing digest mismatch')
    pages = PdfReader(BytesIO(body)).pages
    cover = pages[0].extract_text() if pages else ''
    identity = re.search(rf'{re.escape(company["name"])}[\s\S]{{0,120}}?{TITLE.pattern}', cover)
    reversed_identity = (
        re.search(rf'{re.escape(company["name"])}[\s\S]{{0,120}}?{REVERSED_TITLE.pattern}', cover)
        if not identity else None
    )
    if identity:
        confirmed = filing_period(identity) == period
    elif reversed_identity:
        kind_text, year_text = reversed_identity.groups()
        rev_period = f'{year_text}-Q' + ('2' if kind_text in {'半年度报告', '中期报告'} else '4')
        confirmed = rev_period == period
    else:
        # Some published annual PDFs render their cover with a broken Chinese font mapping.
        # The issuer's verified exchange code and the running year heading independently identify it.
        issuer_code = company.get('securitiesCode')
        year_zh = period[:4].translate(str.maketrans('0123456789', '零一二三四五六七八九'))
        front = '\n'.join(page.extract_text() or '' for page in pages[1:8])
        confirmed = (period.endswith('-Q4') and issuer_code and
                     re.search(rf'[:：]\s*{re.escape(issuer_code)}\b', cover) and
                     re.search(rf'{year_zh}年(?:年度报告|年报)\s*[|｜]', front))
    if not confirmed:
        raise ValueError('unconfirmed securities filing identity')
    quarter = int(period[-1])
    year, month = int(period[:4]), quarter * 3
    day = (31, 30, 30, 31)[quarter - 1]
    facts, summary, shareholders = {}, {}, []
    observed = date(year, month, day).isoformat()
    for number, page in enumerate(pages, 1):
        text = page.extract_text()
        for field, cells in _statement_facts(text, number, period, original, year, month, day).items():
            for cell in cells:
                if all(existing['subject_scope'] != cell['subject_scope'] for existing in facts.get(field, ())):
                    facts.setdefault(field, []).append(cell)
        summary.update(_summary_facts(text, number, period, original, month))
        if '前十名股东持股情况' in text and '期末持股数量' in text:
            section = text.split('前十名股东持股情况', 1)[1]
            for row in re.finditer(rf'(?m)^([^\n]+?)\s+国有法人\s+({AMOUNT})[%％]\s+({AMOUNT})\s+', section):
                shareholders.append(dict(kind='shareholding', observedOn=observed,
                    locator=f'第{number}页 前十名股东持股情况：{row[0].strip()}',
                    value=dict(holder=row[1].strip(), percent=row[2], shares=int(row[3].replace(',', '')),
                               scope='direct')))
    issues = []
    scales = {'人民币元': 1, '人民币万元': 10_000, '人民币百万元': 1_000_000}
    for field, cells in summary.items():
        for cell in cells:
            observations = facts.setdefault(field, [])
            match = next((item for item in observations if (item['basis'], item['subject_scope'])
                          == (cell['basis'], cell['subject_scope'])), None)
            if match is None:
                observations.append(cell)
                continue
            statement_amount = Decimal(match['value']) * scales[match['unit']]
            summary_amount = Decimal(cell['value']) * scales[cell['unit']]
            if statement_amount != summary_amount:
                issues.append({'reason': 'summary_statement_mismatch', 'field': field,
                               'statement': match['evidence'], 'summary': cell['evidence']})
    return {'company_id': company['id'], 'company_name': company['name'], 'period': period,
            'report_type': 'securities_quarterly_report', 'original': original, 'facts': facts, 'issues': issues, 'shareholders': shareholders,
            'missing_fields': [field for field in (*STATEMENT_ROWS, 'netProfitAttributableToParent')
                               if field not in facts]}
