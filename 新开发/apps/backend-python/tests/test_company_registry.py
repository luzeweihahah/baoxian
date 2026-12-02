import json
import unittest

from baoxian_api.axa_adapter import IcbcAxaLifeAdapter
from baoxian_api.company_registry import CompanyRegistry
from baoxian_api.cpic_adapter import CpicLifeAdapter
from baoxian_api.pa_adapter import PingAnLifeAdapter
from baoxian_api.picc_adapter import PiccLifeCatalogAdapter
from baoxian_api.post_adapter import PostLifeAdapter


class CompanyRegistryTests(unittest.IsolatedAsyncioTestCase):
    def test_icbc_axa_life_registration_requires_the_legal_company_and_domain(self):
        registry = CompanyRegistry(object())
        company = {'name': '工银安盛人寿保险有限公司', 'officialSiteUrl': 'https://www.icbc-axa.com'}
        self.assertIsInstance(registry.catalog_for(company, []), IcbcAxaLifeAdapter)
        for other in ({**company, 'name': '安盛保险有限公司'},
                      {**company, 'officialSiteUrl': 'https://icbc-axa.com.example.org'}):
            self.assertNotIsInstance(registry.catalog_for(other, []), IcbcAxaLifeAdapter)

    def test_cpic_life_requires_its_legal_name_and_official_domain(self):
        registry = CompanyRegistry(object())
        name = '中国太平洋人寿保险股份有限公司'
        site = 'https://www.cpic.com.cn/xrsbx/'
        self.assertIsInstance(registry.catalog_for({'name': name, 'officialSiteUrl': site}, []), CpicLifeAdapter)
        for other_name, other_site in (
            ('中国太平洋财产保险股份有限公司', site),
            (name, 'https://cpic.com.cn.example.org/'),
        ):
            with self.subTest(name=other_name, site=other_site):
                adapter = registry.catalog_for({'name': other_name, 'officialSiteUrl': other_site}, [])
                self.assertNotIsInstance(adapter, CpicLifeAdapter)

    def test_picc_life_registration_excludes_other_group_entities(self):
        registry = CompanyRegistry(object())
        name = '中国人民人寿保险股份有限公司'
        company = {'name': name, 'officialSiteUrl': 'https://www.picclife.com'}
        self.assertIsInstance(registry.catalog_for(company, []), PiccLifeCatalogAdapter)
        other = {**company, 'name': '中国人民健康保险股份有限公司'}
        self.assertNotIsInstance(registry.catalog_for(other, []), PiccLifeCatalogAdapter)

    def test_post_life_registration_requires_the_official_domain(self):
        registry = CompanyRegistry(object())
        company = {'name': '中邮人寿保险股份有限公司', 'officialSiteUrl': 'https://www.chinapost-life.com'}
        self.assertIsInstance(registry.catalog_for(company, []), PostLifeAdapter)
        other = {**company, 'officialSiteUrl': 'https://www.chinapost.com.cn'}
        self.assertNotIsInstance(registry.catalog_for(other, []), PostLifeAdapter)

    def test_ping_an_life_registration_excludes_other_group_entities(self):
        registry = CompanyRegistry(object())
        company = {'name': '中国平安人寿保险股份有限公司', 'officialSiteUrl': 'https://life.pingan.com'}
        self.assertIsInstance(registry.catalog_for(company, []), PingAnLifeAdapter)
        other = {**company, 'officialSiteUrl': 'https://health.pingan.com'}
        self.assertNotIsInstance(registry.catalog_for(other, []), PingAnLifeAdapter)

    async def test_other_group_subsidiaries_use_their_own_site(self):
        for site in ('https://yl.pingan.com', 'https://health.pingan.com', 'https://health.cpic.com.cn'):
            with self.subTest(site=site):
                urls = []
                class Gateway:
                    async def fetch_page(self, url, request=None):
                        urls.append(url); return {'url': url, 'html': '<html></html>'}
                await CompanyRegistry(Gateway()).discover_documents({'id': 1, 'name': '集团其他公司', 'officialSiteUrl': site}, [{'id': 1, 'name': '示例保险'}])
                self.assertEqual(urls, [site])

    async def test_matching_domain_does_not_select_another_legal_entity(self):
        urls = []

        class Gateway:
            async def fetch_page(self, url, request=None):
                urls.append((url, request))
                return {'url': url, 'html': '<html></html>'}

        site = 'https://www.aia.com.cn/'
        await CompanyRegistry(Gateway()).discover_documents(
            {'id': 1, 'name': '集团内另一法人', 'officialSiteUrl': site}, [{'id': 7, 'name': '样品'}],
        )
        self.assertEqual(urls, [(site, None)])

    async def test_aia_successfully_read_empty_directory_is_not_a_page_failure(self):
        class Gateway:
            async def fetch_page(self, url, request=None): return {'url': url, 'html': json.dumps({'success': True, 'product_publish': {'totalPage': 1, 'records': []}})}
        result = await CompanyRegistry(Gateway()).discover_documents({'id': 1, 'name': '友邦人寿保险有限公司', 'officialSiteUrl': 'https://www.aia.com.cn'}, [{'id': 7, 'name': '历史产品', 'salesStatus': 'on_sale'}])
        self.assertEqual(result['candidates'], [])
        self.assertEqual(result['pageFailures'], [])

    async def test_chinalife_complete_empty_catalog_establishes_absence(self):
        class Gateway:
            async def fetch_page(self, url, request=None): return {'url': url, 'html': json.dumps({'count': 0, 'list': []})}
        result = await CompanyRegistry(Gateway()).discover_documents({'id': 1, 'name': '中国人寿保险股份有限公司', 'officialSiteUrl': 'https://www.e-chinalife.com'}, [{'id': 7, 'name': '历史产品'}])
        self.assertEqual(result['candidates'], [])
        self.assertEqual(result['pageFailures'], [])
        self.assertEqual(result['notFoundProductIds'], [7])

    async def test_aia_domain_uses_aia_endpoint(self):
        class Gateway:
            async def fetch_page(self, url, request=None):
                self.url = url
                on_sale = json.loads(request['body'])['status'] == '在售'
                rows = [{'productName': '示例保险', 'productStatus': '在售', 'productItem': 'terms/a'}] if on_sale else []
                return {'url': url, 'html': json.dumps({'success': True, 'product_publish': {
                    'totalPage': int(on_sale), 'records': rows,
                }}, ensure_ascii=False)}
        gateway = Gateway()
        result = await CompanyRegistry(gateway).discover_documents({'id': 1, 'name': '友邦人寿保险有限公司', 'officialSiteUrl': 'https://www.aia.com.cn'}, [
            {'id': 7, 'name': '示例保险', 'salesStatus': 'on_sale'},
            {'id': 8, 'name': '示例保险', 'salesStatus': 'stopped'},
        ])
        self.assertIn('cws.aia.com.cn', gateway.url)
        self.assertEqual(result['candidates'][0]['productIds'], [7, 8])
        self.assertEqual(result['candidates'][0]['matchStatus'], 'ambiguous')
        self.assertEqual(result['candidates'][0]['type'], 'clause')
        self.assertEqual(result['notFoundProductIds'], [])
        self.assertEqual(result['unsearchedProductIds'], [])
        self.assertEqual(result['pageFailures'], [])

    async def test_other_insurers_use_generic_adapter_for_now(self):
        urls = []
        class Gateway:
            async def fetch_page(self, url, request=None):
                urls.append(url)
                return {'url': url, 'html': '<html></html>'}
        await CompanyRegistry(Gateway()).discover_documents({'id': 1, 'name': '平安', 'officialSiteUrl': 'https://life.pingan.com'}, [{'id': 7, 'name': '产品'}])
        self.assertEqual(urls, ['https://life.pingan.com'])
