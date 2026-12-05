"""Collect AIA disclosure snapshots with their same-response source evidence."""

import asyncio
from datetime import datetime, timezone
from hashlib import sha256

from ..company_adapter import normalize_text
from ..official_catalog import CatalogReader
from ..official_identity import read_official_filing
from ..products import list_company_catalog_products
from .aia import AiaDividendReader, fetch_public_aia
from .product_matching import match_dividend_product


def _check_source(source, body):
    if len(body) != source['bytes'] or sha256(body).hexdigest() != source['sha256']:
        raise ValueError('dividend_source_hash_mismatch')


async def read_dividend_original(storage, source):
    original = (await storage.get(source['storageKey']))['body']
    _check_source(source, original)
    return original


async def _save_source(storage, source, original, *, namespace='aia'):
    _check_source(source, original)
    key = f"dividends/{namespace}/{source['sha256']}.json"
    await storage.put_if_absent(key, original, 'application/json')
    return {**source, 'storageKey': key}


class AiaDividendIdentity:
    def __init__(self, registry, database):
        self.registry, self.database = registry, database

    async def __call__(self, company):
        company_id = company['id']
        products = await asyncio.to_thread(list_company_catalog_products, self.database, company_id)
        products = [{**product, 'companyId': company_id} for product in products]
        adapter = self.registry.catalog_for(company, products)
        # AIA's stopped-sales catalog may reject third and subsequent pages at size 100.
        catalog = await CatalogReader(adapter).walk(page_size=50)
        return products, catalog, {}

    async def read_terms(self, url):
        return await read_official_filing(self.registry.gateway, url)


async def _association(company_id, name, source, rows, identities, read_terms):
    products, catalog, terms = identities
    blocks = {}
    for row in rows:
        block_locator = '/' + row['locator'].split('/')[1]
        blocks.setdefault(block_locator, row['series_members'])
    names = {normalize_text(name)} | {
        normalize_text(member['product_name']) for members in blocks.values() for member in members
    }
    if read_terms is not None and catalog is not None:
        local_names = {normalize_text(product['name']) for product in products}
        urls = dict.fromkeys(
            item.url for row in catalog.rows
            if row.identity_role == 'product' and normalize_text(row.name) in names & local_names
            for item in row.attachments if item.kind == 'clause' and item.status == 'available' and item.url
        )
        for url in urls:
            if url not in terms:
                terms[url] = await read_terms(url)

    associations = []
    for locator, members in blocks.items():
        disclosure = {'companyId': company_id, 'productName': name, 'sourceUrl': source['url']}
        if members or '系列' in name:
            disclosure.update(isSeries=True, seriesMembers=[{'productName': member['product_name']} for member in members],
                              seriesRemark='\n'.join(dict.fromkeys(member['raw'] for member in members)))
        result = match_dividend_product(disclosure, products, company_id=company_id,
                                        catalog=catalog, terms_evidence=terms)
        associations.append({**result, 'locator': locator, 'seriesMembers': members})
    return associations


class AiaDividendHistoryProcessor:
    def __init__(self, publish, storage, read_identity, *, fetch=fetch_public_aia, read_terms=None):
        self.publish, self.storage, self.read_identity = publish, storage, read_identity
        self.fetch, self.read_terms = fetch, read_terms

    async def _capture(self, method, *args):
        original = None
        fetched_at = None

        async def fetch(url, payload):
            nonlocal original, fetched_at
            original = await self.fetch(url, payload)
            fetched_at = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
            return original

        result, failure = await getattr(AiaDividendReader(fetch), method)(*args)
        source = failure if failure is not None else result['source']
        if 'sha256' in source:
            source = await _save_source(self.storage, dict(source, fetchedAt=fetched_at), original)
        return result, failure is not None, source

    async def process(self, company_id, product_names=None):
        receipt = {'companyId': company_id, 'catalog': None, 'snapshots': [], 'failures': []}
        identities = await self.read_identity(company_id)
        result, failed, source = await self._capture('read_catalog')
        if failed or not result['options']:
            receipt['failures'].append({**source, 'reason': source.get('reason', 'empty_aia_catalog')})
            return {**receipt, 'status': 'failed'}
        receipt['catalog'] = await asyncio.to_thread(self.publish, company_id, '', source, result['options'], [])
        offered = {option['product_name']: option['locator'] for option in result['options']}
        names = offered if product_names is None else dict.fromkeys(product_names)
        for name in names:
            if name not in offered:
                receipt['failures'].append({'productName': name, 'reason': 'aia_query_option_missing'})
                continue
            source = {}
            try:
                result, failed, source = await self._capture('read_rates', name)
                if failed or not result['rows']:
                    receipt['failures'].append({**source, 'productName': name,
                                                'reason': source.get('reason', 'empty_aia_disclosure')})
                    continue
                source = {**source, 'catalogSnapshotId': receipt['catalog']['id'],
                          'catalogOptionLocator': offered[name]}
                rows = result['rows']
                associations = await _association(company_id, name, source, rows, identities, self.read_terms)
                snapshot = await asyncio.to_thread(self.publish, company_id, name, source, rows, associations)
                receipt['snapshots'].append({'productName': name, **snapshot})
            except Exception as error:
                # A transport or persistence failure on one option must not skip the next option.
                receipt['failures'].append({**source, 'productName': name, 'reason': type(error).__name__})
        status = 'completed' if not receipt['failures'] else 'partial' if receipt['snapshots'] else 'failed'
        return {**receipt, 'status': status}
