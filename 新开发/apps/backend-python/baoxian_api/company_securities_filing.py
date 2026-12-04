"""Read explicitly supplied securities filings with separate financial statement scopes."""

from hashlib import sha256
from io import BytesIO
import re

from pypdf import PdfReader

from .company_disclosures import AMOUNT, PERIOD_ID


QUARTER_NAMES = {'一': '1', '二': '2', '三': '3', '四': '4'}
TITLE = re.compile(r'([0-9]{4})\s*年\s*第?\s*([一二三四])\s*季度报告')
SCOPES = ('consolidated_group', 'reporting_company')
COLUMN_LABELS = ('本集团', '本公司')
MONEY = rf'(?:\({AMOUNT}\)|{AMOUNT})'
COLUMNS = re.compile(r'^本集团\s+本集团\s+本公司\s+本公司\s*$', re.MULTILINE)
UNIT = re.compile(r'金额单位为\s*(人民币(?:百万元|万元|元))')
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


def _fact(original, period, unit, page, basis, scope, label, column, raw):
    value = raw.replace(',', '')
    if value.startswith('('):
        value = '-' + value[1:-1]
    return {'period': period, 'basis': basis, 'subject_scope': scope, 'currency': 'CNY', 'unit': unit,
            'value': value, 'rawValue': raw, 'evidence': {**original, 'page': page, 'row': label, 'column': column}}


def _statement_facts(text, page, period, original, year, month, day):
    unit = UNIT.search(text)
    header = COLUMNS.search(text)
    if not unit or not header:
        return {}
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


def _summary_facts(text, page, period, original, month):
    if '主要会计数据和财务指标' not in text:
        return {}
    unit = re.search(r'单位\s*[:：]\s*(人民币(?:百万元|万元|元))', text)
    header = SUMMARY_COLUMNS.search(text)
    if not unit or not header or tuple(map(int, header.groups())) != (month, month - 2, month):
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
    identity = re.search(rf'^\s*{re.escape(company["name"])}\s*{TITLE.pattern}', cover, re.MULTILINE)
    if not identity or f'{identity[1]}-Q{QUARTER_NAMES[identity[2]]}' != period:
        raise ValueError('unconfirmed securities filing identity')
    quarter = int(period[-1])
    year, month = int(period[:4]), quarter * 3
    day = (31, 30, 30, 31)[quarter - 1]
    facts, summary = {}, {}
    for number, page in enumerate(pages, 1):
        text = page.extract_text()
        facts.update(_statement_facts(text, number, period, original, year, month, day))
        summary.update(_summary_facts(text, number, period, original, month))
    facts.update(summary)
    return {'company_id': company['id'], 'company_name': company['name'], 'period': period,
            'report_type': 'securities_quarterly_report', 'original': original, 'facts': facts,
            'missing_fields': [field for field in (*STATEMENT_ROWS, 'netProfitAttributableToParent')
                               if field not in facts]}
