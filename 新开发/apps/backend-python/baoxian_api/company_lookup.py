"""Read-only company discovery over the local directory and reviewed profile facts."""

from collections import defaultdict
from datetime import date
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from .company_profile import IDENTIFIER_NAMESPACES, _temporal_status


COMPANIES_PATH = '/api/insurance/companies'
IdentifierNamespace = Literal[*IDENTIFIER_NAMESPACES]
LookupName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
LookupCode = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=128)]


class CompanyLookupQuery(BaseModel):
    model_config = ConfigDict(extra='forbid')

    name: LookupName | None = None
    code: LookupCode | None = None
    namespace: IdentifierNamespace | None = None
    as_of: date | None = None

    @model_validator(mode='after')
    def validate_filter(self):
        if self.code is not None:
            if not self.code.strip() or self.code.strip() != self.code:
                raise ValueError('code must be a nonempty exact identifier string')
            if self.name is not None:
                raise ValueError('name and code are alternative filters')
        elif self.namespace is not None:
            raise ValueError('namespace requires code')
        return self


class CompanyMatch(BaseModel):
    kind: Literal['directory_name', 'legal_name', 'alias', 'former_name', 'identifier']
    value: str
    namespace: IdentifierNamespace | None = None
    fact_id: int | None = None
    temporal_status: str | None = None
    observed_on: date | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    source_kind: str | None = None
    source_url: str | None = None
    locator: str | None = None
    original_url: str | None = None


class CompanyCandidate(BaseModel):
    company_id: int
    name: str
    matches: list[CompanyMatch]


class CompanyLookupResult(BaseModel):
    as_of: date
    candidates: list[CompanyCandidate]


def _name(value):
    return ' '.join(value.split()).casefold()


def _match(row, fact, status, kind, value, **fields):
    source = json.loads(row['source'])
    return dict(kind=kind, value=value, fact_id=row['id'], temporal_status=status,
                observed_on=fact.get('observedOn'), valid_from=fact.get('validFrom'),
                valid_to=fact.get('validTo'), source_kind=source['kind'], source_url=source['url'],
                locator=fact['locator'],
                original_url=f"{COMPANIES_PATH}/{row['company_id']}/materials/profile-originals/{row['id']}",
                **fields)


def _name_matches(directory, profile, name, as_of):
    matches = defaultdict(list)
    for company in directory:
        if name in _name(company['name']):
            matches[company['id']].append(dict(kind='directory_name', value=company['name']))
    if profile is not None:
        for row in profile.name_facts():
            fact = json.loads(row['fact'])
            status = _temporal_status(fact, as_of)
            if status is None or status == 'future':
                continue
            value = fact['value']
            for kind, names in (('legal_name', [value['name']]), ('alias', value.get('aliases')),
                                ('former_name', value.get('formerNames'))):
                if not isinstance(names, list):
                    continue
                for candidate in names:
                    if isinstance(candidate, str) and name in _name(candidate):
                        matches[row['company_id']].append(_match(row, fact, status, kind, candidate))
    return matches


def find_companies(companies, profile, query):
    as_of = query.as_of or date.today()
    directory = sorted(companies.list(), key=lambda company: company['id'])
    matches = {}
    if query.code is not None and profile is not None:
        namespace = query.namespace or 'nfra_legal_entity'
        evidence = profile.identification_evidence(namespace, query.code, as_of=as_of)
        matches = {company_id: [_match(row, fact, status, 'identifier', query.code, namespace=namespace)
                                for row, fact, status in points] for company_id, points in evidence.items()}
    elif query.name is not None:
        matches = _name_matches(directory, profile, _name(query.name), as_of.isoformat())
    filtered = query.name is not None or query.code is not None
    candidates = [dict(company_id=company['id'], name=company['name'], matches=matches.get(company['id'], []))
                  for company in directory if not filtered or company['id'] in matches]
    return CompanyLookupResult(as_of=as_of, candidates=candidates).model_dump(mode='json', exclude_none=True)
