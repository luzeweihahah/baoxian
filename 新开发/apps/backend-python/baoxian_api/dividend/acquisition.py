"""Resolve the legal issuer before invoking an official dividend history adapter."""

import asyncio
from urllib.parse import urlsplit

from ..companies import CompanyNotFoundError
from ..company_registry import CompanyRegistry, REGISTRATIONS, domain_matches, official_host
from ..settings import DEFAULTS
from .aia import COMPANY as AIA, DISCLOSURE_URL, fetch_public_aia
from .chinalife import COMPANY as CHINA_LIFE, PAGE_URL, PRODUCT_CODE, ChinaLifeDividendHistoryProcessor
from .cpic import COMPANY as CPIC, PAGE_URL as CPIC_PAGE_URL, CpicDividendHistoryProcessor
from .history import AiaDividendHistoryProcessor, AiaDividendIdentity
from .nci import COMPANY as NCI, PAGE_URL as NCI_PAGE_URL, NciDividendHistoryProcessor
from .pingan import COMPANY as PINGAN, PAGE_URL as PINGAN_PAGE_URL, PingAnDividendHistoryProcessor
from .post import COMPANY as POST, PAGE_URL as POST_PAGE_URL, PostDividendHistoryProcessor
from .taikang import COMPANY as TAIKANG, PAGE_URL as TAIKANG_PAGE_URL, TaikangDividendHistoryProcessor

SOURCE_URLS = {
    AIA: DISCLOSURE_URL,
    CHINA_LIFE: PAGE_URL,
    CPIC: CPIC_PAGE_URL,
    NCI: NCI_PAGE_URL,
    PINGAN: PINGAN_PAGE_URL,
    POST: POST_PAGE_URL,
    TAIKANG: TAIKANG_PAGE_URL,
}


def dividend_request(company, *, names=None, selections=None):
    name, host = company['name'], official_host(company)
    if name not in SOURCE_URLS or not host or not any(
        name == row.legal_name and any(domain_matches(host, domain) for domain in row.domains)
        for row in REGISTRATIONS
    ):
        raise ValueError('dividend_company_not_registered')
    if selections is not None:
        selections = tuple(selections)
    if names is not None:
        names = tuple(names)
    if name == CHINA_LIFE:
        if names is not None or not selections or any(
            not isinstance(code, str) or not PRODUCT_CODE.fullmatch(code) or type(year) is not int
            or not 1000 <= year <= 9999 for code, year in selections
        ):
            raise ValueError('国寿红利任务须单独指定 productSelections')
        return dict(selections=sorted(set(tuple(pair) for pair in selections)))
    if selections is not None or names is not None and (
        not names or any(not isinstance(item, str) or not item.strip() for item in names)
    ):
        raise ValueError('友邦红利任务须使用有效的 productNames')
    return dict(names=sorted(set(names)) if names is not None else None)


class DividendAcquisition:
    def __init__(self, store, storage, gateway, limiter, *, fetch=fetch_public_aia):
        self.store = store
        identity = AiaDividendIdentity(CompanyRegistry(gateway), store)

        async def read_identity(company_id):
            return await identity(await self.company(company_id))

        async def limited_fetch(url, payload):
            async def request():
                await wait_for_domain(urlsplit(url).netloc)
                return await fetch(url, payload)

            return await gateway.retry_transport(request)

        async def wait_for_domain(host):
            await limiter.wait(host, DEFAULTS['domainIntervalMs'])

        self.aia = AiaDividendHistoryProcessor(store.publish, storage, read_identity,
                                               fetch=limited_fetch, read_terms=identity.read_terms)
        self.china_life = ChinaLifeDividendHistoryProcessor(store, storage, gateway.client,
                                                           wait_for_domain=wait_for_domain, retry=gateway.retry_transport)
        self.cpic = CpicDividendHistoryProcessor(store, storage, gateway.client,
                                                 wait_for_domain=wait_for_domain, retry=gateway.retry_transport)
        self.nci = NciDividendHistoryProcessor(store, storage, gateway.client,
                                               wait_for_domain=wait_for_domain, retry=gateway.retry_transport)
        self.pingan = PingAnDividendHistoryProcessor(store, storage, gateway.client,
                                                     wait_for_domain=wait_for_domain, retry=gateway.retry_transport)
        self.post = PostDividendHistoryProcessor(store, storage, gateway.client,
                                                 wait_for_domain=wait_for_domain, retry=gateway.retry_transport)
        self.taikang = TaikangDividendHistoryProcessor(store, storage, gateway.client,
                                                       wait_for_domain=wait_for_domain, retry=gateway.retry_transport)

    async def company(self, company_id):
        row = next((row for row in await asyncio.to_thread(self.store.list) if row['id'] == company_id), None)
        if row is None:
            raise CompanyNotFoundError(company_id)
        return row

    async def process(self, company_id, *, names=None, selections=None, discover=False):
        company = await self.company(company_id)
        name = company['name']
        if discover and name == CHINA_LIFE:
            return await self.china_life.process(company_id, (), discover=True)
        scope = dividend_request(company, names=names, selections=selections)
        if name == CHINA_LIFE:
            return await self.china_life.process(company_id, scope['selections'])
        if name == CPIC:
            return await self.cpic.process(company_id, scope['names'], discover=discover)
        if name == NCI:
            return await self.nci.process(company_id, scope['names'], discover=discover)
        if name == PINGAN:
            return await self.pingan.process(company_id, scope['names'], discover=discover)
        if name == POST:
            return await self.post.process(company_id, scope['names'], discover=discover)
        if name == TAIKANG:
            return await self.taikang.process(company_id, scope['names'], discover=discover)
        return await self.aia.process(company_id, scope['names'])
