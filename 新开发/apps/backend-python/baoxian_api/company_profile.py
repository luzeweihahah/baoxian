"""Import reviewed public evidence and query it by the existing insurance company ID."""

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from urllib.parse import urlsplit

from pymysql.constants.ER import NO_SUCH_TABLE
from pymysql.err import ProgrammingError

from .companies import CompanyNotFoundError, MySQLCompanyService


SOURCE_HOSTS = {
    'regulator': {'www.nfra.gov.cn'},
    'insurer': {'www.aia.com.cn', 'www.e-chinalife.com', 'www.chinalife.com.cn',
                'chinalife.com.cn', 'www.icbc-axa.com'},
    'issuer': {'static.cninfo.com.cn', 'www.sse.com.cn', 'www.icbc.com.cn', 'v.icbc.com.cn'},
}
IDENTIFIER_NAMESPACES = {
    'nfra_legal_entity', 'unified_social_credit', 'sse_security', 'hkex_security',
}
INSTITUTION_EVENTS = {
    'establishment', 'rename', 'relocation', 'license_reissued', 'lost_license',
    'license_revocation', 'cessation', 'license_surrender', 'deregistration',
}
FACT_KINDS = ('legal_entity', 'identifier', 'shareholding', 'shareholding_event',
              'institution', 'institution_event')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def _day(value):
    if isinstance(value, str) and date.fromisoformat(value).isoformat() == value:
        return value
    raise ValueError('Expected date in YYYY-MM-DD format')


def _source_record(source, body):
    url = urlsplit(source['url'])
    if (url.scheme != 'https' or url.hostname not in SOURCE_HOSTS.get(source['kind'], ())
            or url.username is not None or url.port not in (None, 443)):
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
    if start and start <= as_of and (end is None or as_of < end):
        return 'effective'
    if effective_on == as_of:
        return 'effective_event'
    if observed == as_of:
        return 'observed'
    if effective_on and effective_on < as_of:
        return 'prior_event'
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

    async def publish(self, company_id, company_name, source, body, facts):
        """Publish a reviewed projection of one original in an atomic MySQL batch."""
        source = _source_record(source, body)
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
            connection.commit()
        return ids

    def _check_name(self, cursor, company_id, name, *, lock=False):
        if self._get_company(cursor, company_id, lock=lock)['name'] != name:
            raise ValueError('Reviewed legal name does not match the selected company')

    def identify(self, namespace, code, *, as_of=None):
        """Return exact local ID candidates. An external identifier never creates or merges a company."""
        if namespace not in IDENTIFIER_NAMESPACES:
            raise ValueError('Unknown legal-entity identifier namespace')
        _text(code, 128)
        as_of = _day(as_of.isoformat()) if as_of is not None else None
        with self._connect() as connection, connection.cursor() as cursor:
            rows = self._read_facts(cursor, '''SELECT f.company_id, f.fact FROM company_profile_fact f
                WHERE f.identifier_namespace=%s AND f.identifier_code=%s
                AND NOT EXISTS (SELECT 1 FROM company_profile_fact r
                    WHERE r.company_id=f.company_id AND r.revises_fact_id=f.id)''', (namespace, code))
            return sorted({row['company_id'] for row in rows
                           if as_of is None or _temporal_status(json.loads(row['fact']), as_of)
                           in ('effective', 'observed')})

    def read(self, company_id, *, as_of=None, institution_key=None):
        as_of = _day(as_of.isoformat()) if as_of is not None else None
        kinds = FACT_KINDS if institution_key is None else ('institution', 'institution_event')
        coverage = {kind: {'status': 'unknown', 'retainedCount': 0} for kind in kinds}
        with self._connect() as connection, connection.cursor() as cursor:
            company = self._get_company(cursor, company_id)
            rows = self._read_facts(cursor, '''SELECT id, revises_fact_id, fact, source FROM company_profile_fact
                WHERE company_id=%s ORDER BY id''', (company_id,))
            facts = []
            prior = []
            prior_events = []
            unresolved = []
            superseded = []
            replaced_ids = {row['revises_fact_id'] for row in rows}
            for row in rows:
                fact = {**json.loads(row['fact']), 'id': row['id'], 'source': json.loads(row['source'])}
                if institution_key is not None and fact['value'].get('institutionKey') != institution_key:
                    continue
                if row['id'] in replaced_ids:
                    superseded.append({**fact, 'temporalStatus': 'superseded'})
                    continue
                scope = coverage[fact['kind']]
                scope['retainedCount'] += 1
                scope['status'] = 'partial'
                status = _temporal_status(fact, as_of) if as_of else 'retained'
                if status is None:
                    continue
                fact['temporalStatus'] = status
                if status == 'prior_observation':
                    prior.append(fact)
                elif status == 'prior_event':
                    prior_events.append(fact)
                elif status == 'undated':
                    unresolved.append(fact)
                else:
                    facts.append(fact)
        return {'company': company, 'asOf': as_of, 'facts': facts,
                'priorObservations': prior, 'priorEvents': prior_events, 'undatedFacts': unresolved,
                'supersededFacts': superseded, 'coverage': coverage}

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
