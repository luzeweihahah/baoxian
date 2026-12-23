"""Business HTTP routes for quote cases and saved results."""

from asyncio import to_thread
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import ValidationError

from .identity import TenantPrincipal
from .illustration import Conditions, RateConditions
from .illustration_tools import YearsInput, calculate_premium, full_illustration, query_years
from .quote_cases import (
    CaseCalculation, CaseError, CaseInput, CaseList, CaseRevision, CaseUpdate, CaseWrite,
    FullCalculation, PremiumCalculation, SaveResult, SavedResult,
)


def _tenant(request: Request) -> TenantPrincipal:
    principal = request.state.principal
    if not isinstance(principal, TenantPrincipal):
        raise CaseError(403, 'forbidden', '此接口需要租户客户端凭证。')
    return principal


Tenant = Annotated[TenantPrincipal, Depends(_tenant)]


@lru_cache(maxsize=1)
def _engine_version():
    digest = sha256()
    for name in ('illustration.py', 'illustration_tools.py', 'illustration_rules.py',
                 'illustration_rules.json', 'external_cash_value.py', 'cash_value_model.py',
                 'cash_value_projection.py', 'cash_value_calculations.py'):
        digest.update(sha256(Path(__file__).with_name(name).read_bytes()).digest())
    return digest.hexdigest()


def _projection(case, calculation):
    conditions = case['conditions']
    if isinstance(calculation, PremiumCalculation):
        return calculate_premium, RateConditions.model_validate({key: conditions.get(key) for key in RateConditions.model_fields})
    if isinstance(calculation, FullCalculation):
        return full_illustration, Conditions.model_validate(conditions)
    try:
        return query_years, YearsInput.model_validate({**conditions, 'years': calculation.years,
                                                      'metrics': calculation.metrics})
    except ValidationError as error:
        raise CaseError(400, 'validation_error', '方案条件与指定年度不兼容。', details=[
            dict(path='.'.join(map(str, issue['loc'])), message=issue['msg']) for issue in error.errors()
        ]) from None


def _exact_cash_values(raw, output):
    """Archive only monetary values rounded by the public cash value projection."""
    year_key = 'policy_year' if output.get('display') == 'full' else 'year'
    cash_by_year = {row.get('policy_year', row.get('source_year')): row['cash_value']
                    for row in raw['rows'] if row.get('cash_value') is not None}
    rows = [dict(year=row[year_key], cash_value=cash_by_year[row[year_key]])
            for row in output.get('rows', ()) if row.get('cash_value') is not None]
    receipt = dict(encoding='decimal-string', rows=rows)
    exit_result = raw.get('exit')
    if exit_result and exit_result['scenario'] == 'surrender' and exit_result['amount'] is not None:
        receipt['surrender_exit'] = dict(year=exit_result['year'], amount=exit_result['amount'])
        return receipt
    return receipt if rows else None


def mount_quote_cases(router: APIRouter, store, business, illustration_reader, rate_reader):
    @router.post('/api/insurance/cases', response_model=CaseRevision)
    def create_case(data: CaseInput, principal: Tenant):
        request = CaseWrite.for_request(principal, 'create', data)
        previous = store.replay(request)
        if previous is not None:
            return previous
        business.get_product(data.product_id)
        return store.write_revision(request, data)

    @router.get('/api/insurance/cases', response_model=CaseList)
    def list_cases(principal: Tenant, limit: Annotated[int, Query(ge=1, le=200)] = 50,
                   offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0):
        return {'items': store.list(principal, limit=limit, offset=offset)}

    @router.get('/api/insurance/cases/{case_id}', response_model=CaseRevision)
    def read_case(case_id: UUID, principal: Tenant,
                  revision: Annotated[int | None, Query(gt=0, le=2**63 - 1)] = None):
        return store.read(principal, case_id, revision)

    @router.put('/api/insurance/cases/{case_id}', response_model=CaseRevision)
    def update_case(case_id: UUID, data: CaseUpdate, principal: Tenant):
        request = CaseWrite.for_request(principal, 'update', data, case_id=str(case_id))
        previous = store.replay(request)
        if previous is not None:
            return previous
        store.read(principal, case_id)
        business.get_product(data.product_id)
        return store.write_revision(request, data, case_id=str(case_id))

    async def calculate(principal, data):
        case = await to_thread(store.read, principal, data.case_id, data.revision)
        projection, conditions = _projection(case, data.calculation)
        product_id = case['product_id']
        await to_thread(business.get_product, product_id)
        reader = rate_reader if projection is calculate_premium else illustration_reader
        snapshot = await reader(product_id)
        raw, output = await to_thread(business.calculate, product_id, projection, conditions, snapshot=snapshot)
        return case, snapshot, raw, output

    @router.post('/api/insurance/case-calculations')
    async def calculate_case(data: CaseCalculation, principal: Tenant):
        _, _, _, output = await calculate(principal, data)
        return output

    @router.post('/api/insurance/results', response_model=SavedResult)
    async def save_result(data: SaveResult, principal: Tenant):
        request = CaseWrite.for_request(principal, 'save', data)
        previous = await to_thread(store.replay, request)
        if previous is not None:
            return previous
        case, snapshot, raw, output = await calculate(principal, data)
        snapshot_bytes = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(',', ':'),
                                    default=str).encode()
        version = dict(engine_sha256=_engine_version(), snapshot_sha256=sha256(snapshot_bytes).hexdigest(),
                       rate_source=raw.get('rate_source'), cash_value_source=raw.get('source'))
        return await to_thread(store.save_result, request, dict(
            case, calculation=data.calculation.model_dump(mode='json'), data_version=version, result=output,
        ), exact_cash_values=_exact_cash_values(raw, output))

    @router.get('/api/insurance/results/{result_id}', response_model=SavedResult)
    def read_result(result_id: UUID, principal: Tenant):
        return store.read_result(principal, result_id)
