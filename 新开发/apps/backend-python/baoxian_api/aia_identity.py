"""Expand and project AIA catalog matches around a task's writable products."""

import asyncio

from .aia_adapter import STATUS_QUERIES
from .company_adapter import normalize_text


def catalog_product(product):
    confirmed_name = product.get('confirmedName')
    confirmed_status = product.get('confirmedSalesStatus')
    return {
        'id': product['id'],
        'name': confirmed_name if confirmed_name is not None else product['name'],
        'salesStatus': confirmed_status if confirmed_status is not None else product.get('salesStatus') or 'unknown',
    }


async def expand_catalog_products(products, list_company_products, *, sales_statuses=tuple(STATUS_QUERIES)):
    directory_by_status = {
        status: directory
        for directory in sales_statuses
        for status in STATUS_QUERIES[directory][2]
    }

    def identity(product):
        return directory_by_status.get(product['salesStatus']), normalize_text(product['name'])

    identities = {identity(product) for product in products if product['salesStatus'] in directory_by_status}
    if not identities:
        return products

    writable_ids = {product['id'] for product in products}
    company_products = await asyncio.to_thread(list_company_products)
    additional = [
        product for product in map(catalog_product, company_products)
        if product['id'] not in writable_ids and identity(product) in identities
    ]
    return [*products, *additional]


def project_catalog_candidate(candidate, writable_ids):
    identity_ids = candidate['productIds']
    product_ids = [product_id for product_id in identity_ids if product_id in writable_ids]
    if identity_ids != product_ids:
        return {**candidate, 'productIds': product_ids, 'identityCandidateProductIds': identity_ids}
    return candidate
