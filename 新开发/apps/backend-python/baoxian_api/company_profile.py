"""Import reviewed public evidence and query it by the existing insurance company ID."""

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from urllib.parse import urlsplit

from pymysql.constants.ER import NO_SUCH_TABLE
from pymysql.err import ProgrammingError

from .companies import CompanyNotFoundError, MySQLCompanyService
from .company_registry import REGISTRATIONS, domain_matches


SOURCE_HOSTS = {
    'regulator': {'www.nfra.gov.cn'},
    'issuer': {'static.cninfo.com.cn', 'www.sse.com.cn', 'www.icbc.com.cn', 'v.icbc.com.cn'},
}
INSURER_DOMAINS = {item.legal_name: item.domains for item in REGISTRATIONS}
IDENTIFIER_NAMESPACES = ('nfra_legal_entity', 'unified_social_credit', 'sse_security', 'hkex_security')
INSTITUTION_EVENTS = {
    'establishment', 'rename', 'relocation', 'license_reissued', 'lost_license',
    'license_revocation', 'cessation', 'license_surrender', 'deregistration',
}
FACT_KINDS = ('legal_entity', 'identifier', 'shareholding', 'shareholding_event',
              'institution', 'institution_event')
PROFILE_FACT_GROUPS = ('facts', 'priorObservations', 'priorEvents', 'expiredFacts', 'futureFacts',
                       'undatedFacts', 'supersededFacts')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def _day(value):
    if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
        return value
    raise ValueError('Expected date in YYYY-MM-DD format')


def _source_record(source, body, *, company_name=None):
    url = urlsplit(source['url'])
    if source['kind'] == 'insurer':
        domains = (INSURER_DOMAINS.get(company_name, ()) if company_name is not None else
                   (domain for registered in INSURER_DOMAINS.values() for domain in registered))
        trusted = url.hostname and any(domain_matches(url.hostname, domain) for domain in domains)
    else:
        trusted = url.hostname in SOURCE_HOSTS.get(source['kind'], ())
    if (url.scheme != 'https' or not trusted or url.username is not None
            or url.port not in (None, 443)):
        raise ValueError('Source must be a verified public disclosure host')
    digest = sha256(body).hexdigest()
    if source['sha256'] != digest:
        raise ValueError('Original does not match the reviewed SHA-256')
    captured = datetime.fromisoformat(source['capturedAt'])
    if captured.tzinfo is None:
        raise ValueError('Source capture time requires a time zone')
    if source.get('publishedOn') is not None:
        _day(source['publishedOn'])
    content_type = source['contentType']
    if content_type not in ('application/pdf', 'text/html', 'application/json') or not body:
        raise ValueError('Expected a nonempty public PDF, HTML or JSON disclosure')
    if content_type == 'application/pdf' and not body.startswith(b'%PDF-'):
        raise ValueError('Original is not a PDF')
    if content_type == 'application/json':
        json.loads(body)
    return {**source, 'objectKey': f'company-profiles/v1/originals/{digest}'}


def _text(value, limit=None):
    if (not isinstance(value, str) or not value or value.strip() != value
            or (limit is not None and len(value) > limit)):
        raise ValueError('Expected a nonempty string within the field length')
    return value


def _percent(value):
    try:
        amount = Decimal(_text(value))
    except InvalidOperation as error:
        raise ValueError('Expected a decimal percentage') from error
    if not amount.is_finite() or not 0 <= amount <= 100:
        raise ValueError('Shareholding percentage must be between 0 and 100')


def _validate_fact(fact):
    _text(fact['locator'])
    dates = [fact.get(field) for field in ('observedOn', 'validFrom', 'validTo')]
    for value in dates + list(fact.get('dates', {}).values()):
        if value is not None:
            _day(value)
    start, end = fact.get('validFrom'), fact.get('validTo')
    if end and (not start or start >= end):
        raise ValueError('Validity end must follow its confirmed start')

    value = fact['value']
    kind = fact['kind']
    revises = fact.get('revisesFactId')
    if revises is not None and (type(revises) is not int or revises <= 0):
        raise ValueError('Expected a positive fact ID for a revision')
    if kind == 'identifier':
        namespace, code = value['namespace'], _text(value['code'], 128)
        if namespace not in IDENTIFIER_NAMESPACES:
            raise ValueError('Unknown legal-entity identifier namespace')
        return namespace, code
    if kind == 'legal_entity':
        _text(value['name'])
        for field in ('aliases', 'formerNames'):
            names = value.get(field, [])
            if not isinstance(names, list):
                raise ValueError(f'{field} must be a list of names')
            for name in names:
                _text(name, 255)
    elif kind == 'shareholding':
        _text(value['holder'])
        _text(value['scope'])
        _percent(value['percent'])
        if 'shares' in value and (type(value['shares']) is not int or value['shares'] < 0):
            raise ValueError('Expected a nonnegative share count')
    elif kind == 'shareholding_event':
        _text(value['holder'])
        _text(value['event'])
        _percent(value['percent'])
    elif kind == 'institution':
        for field in ('institutionKey', 'name', 'level'):
            _text(value[field])
        for field in ('regulatorCode', 'parentRegulatorCode', 'licenseSerial'):
            if value.get(field) is not None:
                _text(value[field], 128)
    elif kind == 'institution_event':
        _text(value['institutionKey'])
        if value['event'] not in INSTITUTION_EVENTS:
            raise ValueError('Unknown institution event')
        if value['event'] in ('rename', 'relocation'):
            _text(value['previous'])
            _text(value['current'])
    else:
        raise ValueError('Unknown company profile fact kind')
    return None, None


def _temporal_status(fact, as_of):
    start, end = fact.get('validFrom'), fact.get('validTo')
    observed = fact.get('observedOn')
    effective_on = fact.get('dates', {}).get('effectiveOn')
    if start:
        if as_of < start:
            return 'future'
        if end and as_of >= end:
            return 'expired'
        return 'effective'
    if effective_on == as_of:
        return 'effective_event'
    if effective_on and effective_on < as_of:
        return 'prior_event'
    if effective_on and effective_on > as_of:
        return 'future'
    if observed == as_of:
        return 'observed'
    if observed and observed < as_of:
        return 'prior_observation'
    if not start and not observed and not effective_on:
        return 'undated'
    return None


class CompanyProfileUnavailable(Exception):
    code = 'company_profile_unavailable'
    message = '保司主档表未就绪，请检查产品库的 006 迁移。'


class CompanyProfile(MySQLCompanyService):
    def __init__(self, database_url, storage=None):
        super().__init__(database_url)
        self.storage = storage

    def _get_company(self, cursor, company_id, *, lock=False):
        query = 'SELECT * FROM company WHERE id=%s'
        cursor.execute(query + (' FOR UPDATE' if lock else ''), (company_id,))
        row = cursor.fetchone()
        if row is None:
            raise CompanyNotFoundError(company_id)
        return self._company(row)

    @staticmethod
    def _read_facts(cursor, query, parameters):
        # Only these queries target the optional profile table.
        try:
            cursor.execute(query, parameters)
        except ProgrammingError as error:
            if error.args[0] != NO_SUCH_TABLE:
                raise
            raise CompanyProfileUnavailable(CompanyProfileUnavailable.message) from error
        return cursor.fetchall()

    async def publish(self, company_id, company_name, source, body, facts, *, publish_observation=None):
        """Publish a reviewed projection of one original in an atomic MySQL batch."""
        source = _source_record(source, body, company_name=company_name)
        identity_source = {key: value for key, value in source.items() if key != 'capturedAt'}
        source_json = _json(source)
        rows = []
        for fact in facts:
            namespace, code = _validate_fact(fact)
            payload = _json(fact)
            identity = sha256(_json([fact, identity_source]).encode('utf-8')).digest()
            rows.append((company_id, fact['kind'], namespace, code, fact.get('revisesFactId'),
                         identity, payload, source_json))
        if not rows:
            raise ValueError('Expected at least one reviewed fact')
        with self._connect() as connection, connection.cursor() as cursor:
            self._check_name(cursor, company_id, company_name)

        key = source['objectKey']
        if not await self.storage.put_if_absent(key, body, source['contentType']):
            await self._read_object(source)

        with self._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            self._check_name(cursor, company_id, company_name, lock=True)
            ids = []
            for row in rows:
                _, kind, _, _, revises, _, _, _ = row
                if revises is not None:
                    cursor.execute('SELECT id FROM company_profile_fact WHERE company_id=%s AND kind=%s AND id=%s',
                                   (company_id, kind, revises))
                    if cursor.fetchone() is None:
                        raise ValueError('Revision must reference a fact of the same company and kind')
                cursor.execute('''INSERT INTO company_profile_fact
                    (company_id, kind, identifier_namespace, identifier_code, revises_fact_id, fact_sha256, fact, source)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)''', row)
                ids.append(cursor.lastrowid)
            result = publish_observation(cursor) if publish_observation else ids
            connection.commit()
        return result

    def _check_name(self, cursor, company_id, name, *, lock=False):
        if self._get_company(cursor, company_id, lock=lock)['name'] != name:
            raise ValueError('Reviewed legal name does not match the selected company')

    def _lookup_facts(self, condition, params=()):
        with self._connect() as connection, connection.cursor() as cursor:
            return self._read_facts(cursor, '''SELECT f.id, f.company_id, f.fact, f.source FROM company_profile_fact f
                WHERE ''' + condition + '''
                AND NOT EXISTS (SELECT 1 FROM company_profile_fact r
                    WHERE r.company_id=f.company_id AND r.revises_fact_id=f.id)
                ORDER BY f.id''', params)

    def name_facts(self):
        return self._lookup_facts("f.kind='legal_entity'")

    def identify(self, namespace, code, *, as_of=None):
        """Return exact local ID candidates without creating or merging a company."""
        return sorted(self.identification_evidence(namespace, code, as_of=as_of))

    def identification_evidence(self, namespace, code, *, as_of=None):
        """Keep eligible interval evidence and the latest observation per candidate."""
        if namespace not in IDENTIFIER_NAMESPACES:
            raise ValueError('Unknown legal-entity identifier namespace')
        _text(code, 128)
        day = _day(as_of.isoformat()) if as_of is not None else None
        rows = self._lookup_facts('f.identifier_namespace=%s AND f.identifier_code=%s', (namespace, code))
        intervals = defaultdict(list)
        observations = defaultdict(list)
        latest_end = {}
        for row in rows:
            fact = json.loads(row['fact'])
            status = _temporal_status(fact, day) if day else 'retained'
            company_id = row['company_id']
            if status in ('observed', 'prior_observation'):
                observations[company_id].append((row, fact, status))
            elif status in ('effective', 'retained'):
                intervals[company_id].append((row, fact, status))
            elif status == 'expired':
                latest_end[company_id] = max(fact['validTo'], latest_end.get(company_id, ''))
        for company_id, points in observations.items():
            latest = max(fact['observedOn'] for _, fact, _ in points)
            if latest >= latest_end.get(company_id, ''):
                intervals[company_id].extend(point for point in points if point[1]['observedOn'] == latest)
        return dict(intervals)

    def read(self, company_id, *, as_of=None, institution_key=None):
        as_of = _day(as_of.isoformat()) if as_of is not None else None
        kinds = FACT_KINDS if institution_key is None else ('institution', 'institution_event')
        coverage = {kind: {'status': 'unknown', 'retainedCount': 0} for kind in kinds}
        with self._connect() as connection, connection.cursor() as cursor:
            company = self._get_company(cursor, company_id)
            rows = self._read_facts(cursor, '''SELECT id, revises_fact_id, fact, source FROM company_profile_fact
                WHERE company_id=%s ORDER BY id''', (company_id,))
            groups = {group: [] for group in PROFILE_FACT_GROUPS}
            group_by_status = {
                'prior_observation': 'priorObservations', 'prior_event': 'priorEvents',
                'expired': 'expiredFacts', 'future': 'futureFacts', 'undated': 'undatedFacts',
            }
            replaced_ids = {row['revises_fact_id'] for row in rows}
            for row in rows:
                fact = {**json.loads(row['fact']), 'id': row['id'], 'source': json.loads(row['source'])}
                if fact['kind'] not in coverage or (
                        institution_key is not None and fact['value'].get('institutionKey') != institution_key):
                    continue
                if row['id'] in replaced_ids:
                    groups['supersededFacts'].append({**fact, 'temporalStatus': 'superseded'})
                    continue
                scope = coverage[fact['kind']]
                scope['retainedCount'] += 1
                scope['status'] = 'partial'
                status = _temporal_status(fact, as_of) if as_of else 'retained'
                if status is None:
                    continue
                fact['temporalStatus'] = status
                groups[group_by_status.get(status, 'facts')].append(fact)
        return {'company': company, 'asOf': as_of, **groups, 'coverage': coverage}

    async def _read_object(self, source):
        result = await self.storage.get(source['objectKey'])
        if sha256(result['body']).hexdigest() != source['sha256']:
            raise ValueError('Stored company profile original failed SHA-256 verification')
        return result

    async def read_original(self, company_id, fact_id):
        with self._connect() as connection, connection.cursor() as cursor:
            rows = self._read_facts(cursor, 'SELECT source FROM company_profile_fact WHERE company_id=%s AND id=%s',
                                    (company_id, fact_id))
        if not rows:
            raise LookupError('No company profile original for the selected company and fact')
        source = json.loads(rows[0]['source'])
        result = await self._read_object(source)
        return {'body': result['body'], 'source': source, 'contentType': source['contentType']}
