"""Expand and project AIA catalog matches around a task's writable products."""

import asyncio

from .company_adapter import normalize_text


def catalog_product(product):
    confirmed_name = product.get('confirmedName')
    confirmed_status = product.get('confirmedSalesStatus')
    result = {
        'id': product['id'],
        'name': confirmed_name if confirmed_name is not None else product['name'],
        'salesStatus': confirmed_status if confirmed_status is not None else product.get('salesStatus') or 'unknown',
    }
    if 'filingEvidence' in product:
        result['filingEvidence'] = product['filingEvidence']
    return result


async def expand_catalog_products(products, list_company_products):
    if not products:
        return products
    company_products = await asyncio.to_thread(list_company_products)
    company_by_id = {product['id']: product for product in company_products}
    writable_ids = {product['id'] for product in products}
    names = {normalize_text(product['name']) for product in products}
    additional = [
        product for product in map(catalog_product, company_products)
        if product['id'] not in writable_ids and normalize_text(product['name']) in names
    ]
    selected = []
    for product in products:
        current = company_by_id.get(product['id'], product)
        if 'filingEvidence' in current:
            product = {**product, 'filingEvidence': current['filingEvidence']}
        selected.append(product)
    return [*selected, *additional]


def project_catalog_candidate(candidate, writable_ids):
    identity_ids = candidate['productIds']
    product_ids = [product_id for product_id in identity_ids if product_id in writable_ids]
    if identity_ids != product_ids:
        return {**candidate, 'productIds': product_ids, 'identityCandidateProductIds': identity_ids}
    return candidate
