"""Evaluate a single year's historical scenario separately from the brochure."""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP, localcontext
import operator
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .brochure import EVIDENCE, filing_key


DIVIDEND_KINDS = Literal['cash', 'increased', 'terminal']
METHODS = Literal['take_cash', 'accumulate_interest', 'paid_up']
READ_MODES = Literal['auto', 'live', 'snapshot']
OPERATORS = {'lt': operator.lt, 'le': operator.le, 'ge': operator.ge, 'gt': operator.gt}
YEAR = Annotated[int, Field(ge=1, le=200)]
SHA256 = Annotated[str, Field(pattern=r'^[0-9a-f]{64}$')]
SHORT_TEXT = Annotated[str, Field(min_length=1, max_length=200)]
CONFIRMATION = Annotated[str, Field(min_length=1, max_length=500)]


class ConfirmedDenominator(BaseModel):
    """Caller-attested evidence for the same sale and applicable scenario."""

    model_config = ConfigDict(extra='forbid')
    amount: Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=8)]
    currency: Annotated[str, Field(pattern=r'^[A-Z]{3}$')]
    unit: Literal['currency_amount', 'sum_assured']
    kind: DIVIDEND_KINDS
    method: METHODS
    group_id: SHORT_TEXT
    notice_sha256: SHA256
    brochure_sha256: SHA256
    case_id: SHORT_TEXT
    policy_year: YEAR
    anniversary: date
    basis: Literal['same_sale_illustration']
    decimals: Annotated[int, Field(ge=0, le=8)]
    rounding: Literal['half_up']
    posting: Literal['at_policy_anniversary']
    source_url: Annotated[str, Field(max_length=1024)]
    value_evidence: CONFIRMATION
    applicability_evidence: CONFIRMATION
    precision_timing_evidence: CONFIRMATION

    @field_validator('source_url')
    @classmethod
    def http_reference(cls, url):
        result = urlsplit(url)
        if result.scheme not in ('https', 'http') or not result.hostname or result.username is not None:
            raise ValueError('requires an HTTP(S) evidence URL without credentials')
        return url

    @field_validator('value_evidence', 'applicability_evidence', 'precision_timing_evidence')
    @classmethod
    def nonblank_reference(cls, value):
        if not value.strip():
            raise ValueError('requires a nonblank evidence reference')
        return value


class DividendRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    filing: SHORT_TEXT | None = None
    document_id: Annotated[int, Field(gt=0)] | None = None
    case_id: SHORT_TEXT | None = None
    method: METHODS | None = None
    conditions: dict[SHORT_TEXT, int | SHORT_TEXT | None] = Field(default_factory=dict, max_length=16)
    policy_year: YEAR
    kind: DIVIDEND_KINDS
    notice_keys: list[SHORT_TEXT] | None = Field(default=None, min_length=1, max_length=4)
    group_id: SHORT_TEXT | None = None
    account: SHORT_TEXT | None = None
    signed_on: date | None = None
    effective_on: date | None = None
    anniversary: date | None = None
    source_mode: READ_MODES = 'auto'
    denominator: ConfirmedDenominator | None = None


def anniversary_for(request):
    anniversary = request.anniversary
    if request.effective_on is not None:
        try:
            derived = request.effective_on.replace(year=request.effective_on.year + request.policy_year)
        except ValueError:
            # An explicit anniversary is needed when the calendar date has no equivalent.
            if (anniversary is None or anniversary.year != request.effective_on.year + request.policy_year
                    or (anniversary.month, anniversary.day) not in ((2, 28), (3, 1))):
                return None, 'anniversary_date_required'
            derived = anniversary
        if anniversary and anniversary != derived:
            return None, 'anniversary_effective_date_mismatch'
        anniversary = derived
    if anniversary is None:
        return None, 'anniversary_date_required'
    if request.signed_on is not None:
        if request.effective_on is not None:
            if request.signed_on > request.effective_on:
                return anniversary, 'policy_dates_out_of_order'
        else:
            earliest_year = request.signed_on.year + request.policy_year
            if earliest_year > 9999:
                return anniversary, 'policy_dates_out_of_order'
            try:
                earliest = request.signed_on.replace(year=earliest_year)
            except ValueError:
                earliest = date(earliest_year, 2, 28)
            if anniversary < earliest:
                return anniversary, 'policy_dates_out_of_order'
    return anniversary, None


def annotate_version(row):
    for version in EVIDENCE['notice_versions']:
        if (row['group_id'] == version['group_id'] and row['label'] == version['label']
                and row['batch'] == {'basis': 'signed_on', 'date': version['cutoff'],
                                     'operator': version['batch_operator']}):
            clause = {'url': version['clause_url'], 'sha256': version['clause_sha256'], 'locator': '第 1 页备案号'}
            return {**row, 'filing': version['filing'], 'clause': clause,
                    'version_evidence': [*EVIDENCE['version_evidence'], clause]}
    return {**row, 'filing': None, 'clause': None, 'version_evidence': []}


def applicability(row, request, product, anniversary, date_issue):
    issues = []
    if row['period_kind'] != 'annual':
        issues.append('historical_average_reference_only')
    if row['filing'] is None:
        issues.append('notice_filing_unverified')
    elif filing_key(row['filing']) != filing_key(product.get('filingNumber')):
        issues.append('notice_filing_mismatch')
    elif not any(source.get('type') == 'clause' and source.get('linkStatus') == 'current'
                 and source.get('downloadUrl') == row['clause']['url']
                 for source in product.get('sources', ())):
        issues.append('official_clause_link_unverified')
    if request.account != row['account']:
        issues.append('account_mismatch')
    batch = row['batch']
    if batch is not None:
        value = getattr(request, batch['basis'])
        if value is None:
            issues.append(batch['basis'] + '_required')
        elif not OPERATORS[batch['operator']](value, date.fromisoformat(batch['date'])):
            issues.append('notice_batch_mismatch')
    elif row['qualifier'] and row['account'] is None:
        issues.append('notice_qualifier_unresolved')
    period = row['anniversary_period']
    if date_issue is not None:
        issues.append(date_issue)
    if period is None:
        issues.append('notice_anniversary_period_unknown')
    elif anniversary is not None and not period['from'] <= anniversary.isoformat() <= period['through']:
        issues.append('anniversary_outside_notice_period')
    return issues


def history_for(product, request, notices, anniversary, date_issue):
    output = []
    for parsed in notices:
        source = parsed['source']
        if source['company'] != product['companyName']:
            continue
        for candidate in parsed['rows']:
            if candidate['product_name'] != product['name']:
                continue
            row = annotate_version(candidate)
            output.append({**row, 'source': source, 'issues': applicability(
                row, request, product, anniversary, date_issue)})
    return output


def estimate(request, illustration, history, anniversary, filing_issue):
    issues = [filing_issue] if filing_issue else []
    if illustration['status'] != 'available':
        issues.append(illustration['status'])
    observations = [value for value in illustration.get('observations', ())
                    if value['tier'] == 'dividend' and value['dividend_kind'] == request.kind]
    if len(observations) != 1:
        issues.append('same_kind_brochure_amount_unavailable')
    elif observations[0]['status'] != 'printed':
        issues.append('brochure_amount_unavailable')
    matches = [row for row in history if row['group_id'] == request.group_id]
    if request.group_id is None:
        issues.append('disclosure_group_required')
    elif len(matches) != 1:
        issues.append('disclosure_group_not_found' if not matches else 'disclosure_group_ambiguous')
    else:
        selected = matches[0]
        issues.extend(selected['issues'])
        rate = selected['rates'][request.kind]
        if rate['status'] != 'published':
            issues.append('disclosure_rate_' + rate['status'])
    denominator = request.denominator
    if denominator is None:
        issues.append('same_sale_denominator_unverified')
    if issues:
        return {'status': 'unresolved', 'issues': issues, 'amount': None}
    amount = observations[0]
    matches_context = (
        denominator.amount == Decimal(amount['value'])
        and denominator.currency == illustration['conditions']['currency'] and denominator.unit == amount['unit']
        and denominator.kind == request.kind and denominator.method == illustration['method']
        and denominator.group_id == request.group_id and denominator.notice_sha256 == selected['source']['sha256']
        and denominator.brochure_sha256 == illustration['source']['sha256'] and denominator.case_id == illustration['case_id']
        and denominator.policy_year == request.policy_year and denominator.anniversary == anniversary
    )
    if not matches_context:
        return {'status': 'unresolved', 'issues': ['denominator_context_mismatch'], 'amount': None}
    quantum = Decimal(1).scaleb(-denominator.decimals)
    with localcontext() as context:
        context.prec = 40
        historical = (denominator.amount * Decimal(rate['percent']) / 100).quantize(quantum, rounding=ROUND_HALF_UP)
    return {
        'status': 'estimated', 'issues': [], 'scope': 'historical_scenario', 'amount': str(historical),
        'currency': denominator.currency, 'unit': denominator.unit, 'kind': request.kind,
        'timing': {'event': denominator.posting, 'date': anniversary.isoformat()},
        'precision': {'decimals': denominator.decimals, 'rounding': denominator.rounding},
        'denominator': denominator.model_dump(mode='json'), 'rate': rate,
        'references': {'brochure': illustration['source'], 'cell': amount['source'], 'notice': selected['source'],
                       'group_id': selected['group_id'], 'version_evidence': selected['version_evidence']},
    }
