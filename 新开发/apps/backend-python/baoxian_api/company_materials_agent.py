"""Keep the conversation view of a company dossier within the Hermes tool budget."""

import json
from typing import Annotated, Literal
from urllib.parse import urlencode

from pydantic import Field

from .company_materials import MATERIALS_PATH, CompanyMaterialsInput


RESULT_CHARS = 8000
SOLVENCY_RATIOS = ('coreSolvencyRatio', 'comprehensiveSolvencyRatio')


class CompanyMaterialsAgentInput(CompanyMaterialsInput):
    detail: Literal['current_solvency', 'solvency_history', 'coverage'] | None = Field(
        default=None, description='续读现行偿付、历史偿付版本或覆盖范围。沿用原 query。',
    )
    offset: Annotated[int, Field(ge=0)] = 0


def _size(result):
    return len(json.dumps(result, ensure_ascii=False, allow_nan=False))


def _pick(row, *keys):
    return {key: row[key] for key in keys if key in row}


def _fact(fact):
    if isinstance(fact, list):
        return [_fact(item) for item in fact]
    return {**_pick(fact, 'value', 'unit', 'period', 'basis', 'currency'),
            'evidence': _pick(fact.get('evidence') or {}, 'page', 'row', 'column')}


def _solvency_rows(result, query):
    if query.categories and 'solvency' not in query.categories:
        return []
    if 'quarters' in result:
        reports = (report for quarter in result['quarters'] for report in quarter['reports'])
    else:
        reports = ({**item['evidence'], 'current': item['current']}
                   for scope in result['coverage']['scopes']
                   if scope['category'] == 'solvency' and scope['unit'] == 'report_version'
                   for item in scope['items'])
    rows = []
    for report in reports:
        candidate = report['candidate']
        source = report['original'] or {}
        facts = report['facts']
        rows.append(dict(
            report_period=candidate['reportPeriod'], version=candidate['version'], current=report['current'],
            status=report['status'], original_url=source.get('original_url'), disclosed_on=candidate.get('disclosedOn'),
            facts={key: _fact(facts[key]) for key in dict.fromkeys((*SOLVENCY_RATIOS, *facts)) if key in facts},
            source_url=source.get('url'), sha256=source.get('sha256'),
            issues=[_pick(issue, 'field', 'reason') for issue in report['issues']],
        ))
    return sorted(rows, key=lambda row: (row['report_period'], row['disclosed_on'] or ''), reverse=True)


def _coverage_rows(result):
    quarters = [dict(source='dossier', category='solvency', report_period=quarter['period'],
                     **_pick(quarter, 'status', 'missing_fields'), item_count=len(quarter['reports']),
                     discovery_count=len(quarter['discoveries'])) for quarter in result.get('quarters', ())]
    scopes = [{**{key: value for key, value in scope.items() if key != 'items'},
               'item_count': len(scope['items'])} for scope in result['coverage']['scopes']]
    return quarters + scopes


def _page(response, key, rows, offset):
    entries = response[key]
    response['page'] = dict(detail=key, total=len(rows), offset=offset, next_offset=None)
    for index in range(offset, len(rows)):
        row = rows[index]
        response['page']['next_offset'] = index + 1 if index + 1 < len(rows) else None
        entries.append(row)
        if _size(response) <= RESULT_CHARS:
            continue
        entries.pop()
        if entries:
            response['page']['next_offset'] = index
            break
        if key != 'coverage':
            identity = _pick(row, 'report_period', 'version', 'current', 'status', 'original_url')
            ratios = {field: _pick(row['facts'][field], 'value', 'unit')
                      for field in SOLVENCY_RATIOS if field in row['facts']}
            entries.append(dict(**identity, facts=ratios, details_in_full_result=True))
        else:
            entries.append(dict(**_pick(row, 'source', 'category', 'status', 'report_period', 'item_count'),
                                details_in_full_result=True))


def company_materials_agent_result(request, result):
    query = request.query
    focused_solvency = query.report_period is not None or set(query.categories or ()) == {'solvency'}
    if request.detail is None and request.offset == 0 and not focused_solvency and _size(result) <= RESULT_CHARS:
        return result

    reports = _solvency_rows(result, request.query) if request.detail != 'coverage' else []
    if request.detail is None and not reports:
        return result
    filters = query.model_dump(mode='json', exclude_unset=True, exclude_none=True)
    url = MATERIALS_PATH.format(company_id=request.company_id)
    if filters:
        url = f'{url}?{urlencode(filters, doseq=True)}'
    detail = request.detail or 'current_solvency'
    response = {detail: [], 'company': result['company'], 'full_result_url': url}
    if request.detail is None:
        response['detail_options'] = ['solvency_history', 'coverage']
    if detail == 'coverage':
        rows = _coverage_rows(result)
    else:
        rows = [row for row in reports if row['current'] == (detail == 'current_solvency')]
    _page(response, detail, rows, request.offset)
    if request.detail is None:
        for key in ('receipt', 'dossier_coverage', 'profile', 'dividend_statistics', 'product_archive', 'upstream_reviews'):
            if result.get(key) is not None:
                response[key] = result[key]
                if _size(response) > RESULT_CHARS:
                    del response[key]
    return response
