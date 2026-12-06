"""Authenticated HTTP routes for the shared company materials query."""

import asyncio
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import Path, Query, Request, Response
from fastapi.responses import JSONResponse

from .company_lookup import COMPANIES_PATH, CompanyLookupQuery, CompanyLookupResult
from .company_materials import CompanyMaterialsQuery, CompanyMaterialsResult, MATERIALS_PATH, PositiveId
from .company_materials_agent import CompanyMaterialsAgentInput, company_materials_agent_result


def mount_company_materials(router, service):
    @router.get(COMPANIES_PATH, response_model=CompanyLookupResult, response_model_exclude_none=True)
    async def find_companies(query: Annotated[CompanyLookupQuery, Query()]):
        return await service.find_companies(query)

    @router.get(MATERIALS_PATH, response_model=CompanyMaterialsResult, response_model_exclude_unset=True)
    async def get_company_materials(
        company_id: PositiveId,
        query: Annotated[CompanyMaterialsQuery, Query()],
        request: Request,
    ):
        raw = await service.read(company_id, query, principal=request.state.principal)
        if query.detail is not None or query.offset > 0:
            base_query = query.model_copy(update={'detail': None, 'offset': 0})
            projected = company_materials_agent_result(
                CompanyMaterialsAgentInput(
                    company_id=company_id, query=base_query, detail=query.detail, offset=query.offset,
                ),
                raw,
            )
            return JSONResponse(content=projected)
        return raw

    @router.get(MATERIALS_PATH + '/originals/{document_id}')
    async def get_company_material_original(company_id: PositiveId, document_id: PositiveId):
        original = await service.read_product_original(company_id, document_id)
        filename = quote(original['filename'] or f'document-{document_id}.pdf', safe='')
        return Response(original['body'], media_type=original['contentType'],
                        headers={'Content-Disposition': f"attachment; filename*=UTF-8''{filename}"})

    @router.get(MATERIALS_PATH + '/dividend-originals/{snapshot_id}')
    async def get_company_dividend_original(company_id: PositiveId, snapshot_id: PositiveId):
        return Response(await service.read_dividend_original(company_id, snapshot_id), media_type='application/json')

    @router.get(MATERIALS_PATH + '/solvency-originals/{digest}')
    async def get_company_solvency_original(company_id: PositiveId, digest: str = Path(pattern=r'^[0-9a-f]{64}$')):
        return Response(await service.read_solvency_original(company_id, digest), media_type='application/pdf')

    @router.get(MATERIALS_PATH + '/profile-originals/{fact_id}')
    async def get_company_profile_original(company_id: PositiveId, fact_id: PositiveId):
        original = await service.dossier.read_profile_original(company_id, fact_id)
        return Response(original['body'], media_type=original['contentType'],
                        headers={'Content-Disposition': 'attachment'})

    @router.get(MATERIALS_PATH + '/securities-originals/{digest}')
    async def get_company_securities_original(company_id: PositiveId, digest: str = Path(pattern=r'^[0-9a-f]{64}$')):
        return Response(await asyncio.to_thread(service.dossier.securities.read, company_id, digest),
                        media_type='application/pdf')

    @router.get(MATERIALS_PATH + '/upstream-originals/{version_id}')
    async def get_company_upstream_original(company_id: PositiveId, version_id: PositiveId):
        original = await service.read_upstream_original(company_id, version_id)
        return Response(original['body'], media_type=original['contentType'],
                        headers={'Content-Disposition': 'attachment', 'X-Content-Type-Options': 'nosniff'})
