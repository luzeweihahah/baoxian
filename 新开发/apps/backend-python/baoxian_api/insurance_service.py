"""Insurance business operations with explicit product IDs and no conversation state."""

from asyncio import to_thread

from .benefits import calculate_benefits
from .benefit_requirements import discover_benefit_requirements
from .conversation_materials import ProductDocumentRead, material_diagnostics, read_product_document
from .illustration import RateConditions, read_external, supported
from .illustration_coverage import ProductCoverageQuery, catalog_coverage
from .illustration_rules import digest
from .illustration_tools import calculate_premium
from .product_distribution import DistributionSalesStatus, summarize_distribution


class InvalidProductQuery(ValueError):
    pass


def product_identity(row):
    return dict(product_id=row['id'], name=row.get('confirmedName') or row['name'],
                company=row.get('companyName'), filing_number=row.get('filingNumber'),
                sales_status=row.get('confirmedSalesStatus') or row.get('salesStatus'))


class InsuranceService:
    """Use synchronous illustration readers; document parsing uses the async document service."""

    def __init__(self, products, read=None, lookup=read_external, *, read_rates=None, documents=None):
        self._products = products
        self._read = read
        self._lookup = lookup
        self._read_rates = read_rates
        self._documents = documents

    def search_products(self, query: str, *, limit: int = 10, offset: int | None = None,
                        company_id: int | None = None, status: str | None = None):
        if not isinstance(query, str) or not 0 < len(query.strip()) <= 255:
            raise InvalidProductQuery('请输入有效的产品名称或关键字')
        filters = dict(offset=offset, company_id=company_id, status=status)
        rows = self._products.list(q=query, limit=limit,
                                   **{key: value for key, value in filters.items() if value is not None})
        return [product_identity(row) for row in rows]

    def get_product(self, product_id: int):
        return self._products.get(product_id)

    def product_coverage(self, query: ProductCoverageQuery):
        return catalog_coverage(self._products, self.read_snapshot, self._lookup, product_identity, query)

    def product_distribution(self, company_id: int, *, sales_status: DistributionSalesStatus | None = None,
                             reviews=None):
        rows = self._products.list(company_id=company_id)
        pending = reviews.count_pending_product_identities(company_id) if reviews is not None else None
        return summarize_distribution(company_id, rows, sales_status=sales_status, pending_review_count=pending)

    def diagnose_product_materials(self, product_id: int):
        return material_diagnostics(self.get_product(product_id))

    async def read_product_document(self, product_id: int, request: ProductDocumentRead):
        """Read a published version without invoking the ingestion pipeline."""
        product = await to_thread(self.get_product, product_id)
        return await read_product_document(self._documents, product, request)

    def read_snapshot(self, product_id: int, *, rates_only: bool = False):
        """Load data for a product already resolved by the caller."""
        reader = (self._read_rates or self._read) if rates_only else self._read
        return reader(product_id)

    def read_insurance_evidence(self, product_id: int, formula_id: int | None = None, *, snapshot=None):
        if snapshot is None:
            self.get_product(product_id)
            snapshot = self.read_snapshot(product_id)
        rules = snapshot if isinstance(snapshot, list) else snapshot['formulas']
        formulas = [
            dict(formula_id=rule['id'], document_id=rule['document_id'], title=rule.get('title'),
                 source_sha256=rule['definition'].get('source_sha256'), definition_sha256=digest(rule['definition']),
                 pages=[{key: page[key] for key in ('document_id', 'page_number', 'layout_key', 'reference', 'status')
                         if key in page} for page in rule.get('evidence_pages', [])],
                 citations=rule.get('evidence', []))
            for rule in rules if supported(product_id, rule)
            and (formula_id is None or rule['id'] == formula_id)
        ]
        return dict(product_id=product_id, formulas=formulas)

    def calculate(self, product_id: int, projection, data: RateConditions, *, snapshot=None):
        """Run an illustration_tools projection and return (raw result, tool output).

        A caller can supply a previously resolved product's snapshot to keep data consistent within a turn.
        """
        if snapshot is None:
            self.get_product(product_id)
            snapshot = self.read_snapshot(product_id, rates_only=projection is calculate_premium)
        return projection(product_id, snapshot, data, self._lookup)

    def benefit_requirements(self, product_id, snapshot, group_keys):
        return discover_benefit_requirements(product_id, snapshot, group_keys)

    def calculate_benefits(self, product_id, snapshot, request):
        return calculate_benefits(product_id, snapshot, request, lookup=self._lookup)
