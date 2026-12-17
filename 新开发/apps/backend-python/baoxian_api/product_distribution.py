"""Read-only distribution of the stable product identities in the local master."""

from collections import defaultdict
from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel


ASSOCIATION_CATEGORIES = {
    f'PubNewProdTypeCode_{index:02d}': name
    for index, name in enumerate(('人寿保险', '年金保险', '健康保险', '意外伤害保险', '委托管理业务'))
}
DistributionSalesStatus = Literal['on_sale', 'off_sale', 'unknown']
_SALES_BUCKETS: dict[str, DistributionSalesStatus] = {
    'on_sale': 'on_sale', 'off_sale': 'off_sale', 'disabled': 'off_sale', 'stopped': 'off_sale',
}


class DistributionProduct(BaseModel):
    product_id: int
    name: str
    filing_number: str | None
    sales_status: str | None
    status_fetched_at: str | None
    confirmed_at: str | None


class DistributionCell(BaseModel):
    category_code: str | None
    category_name: str
    sales_status: DistributionSalesStatus
    count: int
    products: list[DistributionProduct]


class ProductDistribution(BaseModel):
    company_id: int
    sales_status: DistributionSalesStatus | None
    source: Literal['product_master'] = 'product_master'
    catalog_coverage: Literal['not_assessed'] = 'not_assessed'
    observed_at: datetime
    total_products: int
    pending_identity_review_count: int | None
    cells: list[DistributionCell]


def summarize_distribution(company_id, rows, *, sales_status, pending_review_count):
    groups = defaultdict(list)
    for row in rows:
        effective_status = row.get('confirmedSalesStatus') or row.get('salesStatus')
        bucket = _SALES_BUCKETS.get(effective_status, 'unknown')
        if sales_status is not None and bucket != sales_status:
            continue
        code = row.get('categoryCode')
        category = code if code in ASSOCIATION_CATEGORIES else None
        groups[category, bucket].append(DistributionProduct(
            product_id=row['id'], name=row.get('confirmedName') or row['name'],
            filing_number=row.get('filingNumber'), sales_status=effective_status,
            status_fetched_at=row.get('statusFetchedAt'), confirmed_at=row.get('confirmedAt'),
        ))
    cells = [DistributionCell(
        category_code=code, category_name=ASSOCIATION_CATEGORIES.get(code, '未归类'), sales_status=status,
        count=len(products), products=products,
    ) for (code, status), products in sorted(groups.items(), key=lambda group: (group[0][0] or '~', group[0][1]))]
    return ProductDistribution(
        company_id=company_id, sales_status=sales_status, observed_at=datetime.now(timezone.utc),
        total_products=sum(cell.count for cell in cells), pending_identity_review_count=pending_review_count,
        cells=cells,
    )
