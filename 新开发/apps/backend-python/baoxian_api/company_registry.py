from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from .aia_adapter import AiaAdapter
from .axa_adapter import IcbcAxaLifeAdapter
from .chinalife_adapter import ChinaLifeAdapter
from .company_adapter import CompanyAdapter
from .company_gateway import CompanyHttpGateway
from .cpic_adapter import CpicLifeAdapter
from .nci_adapter import NciAdapter
from .official_catalog import CatalogAdapter
from .pa_adapter import PingAnLifeAdapter
from .picc_adapter import PiccLifeCatalogAdapter
from .post_adapter import PostLifeAdapter
from .product_catalog import ProductCatalog
from .sun_adapter import SunLifeAdapter
from .taikang_adapter import TaikangAdapter


def domain_matches(host, domain):
    return host == domain or host.endswith('.' + domain)


def official_host(company):
    try:
        site = urlsplit(company.get('officialSiteUrl') or '')
        return site.hostname if site.scheme in ('http', 'https') else None
    except ValueError:
        return None


@dataclass(frozen=True)
class CatalogRegistration:
    legal_name: str
    domains: tuple[str, ...]
    factory: Callable[[CompanyHttpGateway], CatalogAdapter]


REGISTRATIONS = (
    CatalogRegistration('友邦人寿保险有限公司', ('aia.com.cn',), AiaAdapter),
    CatalogRegistration('中国人寿保险股份有限公司', ('e-chinalife.com', 'chinalife.com.cn'), ChinaLifeAdapter),
    CatalogRegistration('中国太平洋人寿保险股份有限公司', ('cpic.com.cn',), CpicLifeAdapter),
    CatalogRegistration('中国人民人寿保险股份有限公司', ('picclife.com',), PiccLifeCatalogAdapter),
    CatalogRegistration('中邮人寿保险股份有限公司', ('chinapost-life.com',), PostLifeAdapter),
    CatalogRegistration('中国平安人寿保险股份有限公司', ('life.pingan.com',), PingAnLifeAdapter),
    CatalogRegistration('工银安盛人寿保险有限公司', ('icbc-axa.com',), IcbcAxaLifeAdapter),
    CatalogRegistration('泰康人寿保险有限责任公司', ('taikanglife.com',), TaikangAdapter),
    CatalogRegistration('新华人寿保险股份有限公司', ('newchinalife.com',), NciAdapter),
    CatalogRegistration('阳光人寿保险股份有限公司', ('life.sinosig.com',), SunLifeAdapter),
)


class CompanyRegistry:
    key = 'company-registry'

    def __init__(self, gateway, registrations=None):
        self.gateway = gateway
        self.registrations = REGISTRATIONS if registrations is None else tuple(registrations)
        self.fallback = CompanyAdapter('company-official-site', gateway)

    def catalog_for(self, company, products):
        host = official_host(company)
        for registration in self.registrations:
            if (host and company.get('name') == registration.legal_name
                    and any(domain_matches(host, domain) for domain in registration.domains)):
                return registration.factory(self.gateway)
        return self.fallback.for_company(company, products)

    async def discover_documents(self, company, products, *, writable_ids=None):
        return await ProductCatalog(self, company, products).resolve(writable_ids=writable_ids)
