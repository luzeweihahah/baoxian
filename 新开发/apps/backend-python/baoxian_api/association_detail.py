"""Evidence for one association record from its detail and terms homepage."""

import asyncio
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from .association import AssociationGatewayError
from .company_adapter import normalize_text


ATTACHMENT_TYPES = {'03': 'clause', '04': 'rate_table', '05': 'cash_value_table', '06': 'prospectus'}
ATTACHMENT_LABELS = {
    '费率文件': 'rate_table',
    '一年以上的人身险产品现金价值表': 'cash_value_table',
    '一年以上的人身险产品说明书': 'prospectus',
}
FORMATTING = str.maketrans(
    '０１２３４５６７８９〔【［（〕】］）',
    '0123456789[[[[]]]]',
)
HAN = r'[\u3400-\u9fff]'
FILING_NUMBER = re.compile(
    rf'(?P<issuer>(?:{HAN}\s*){{2,40}})[\[〔【［（(]\s*'
    rf'[0-9０-９]{{4}}\s*[\]〕】］）)]\s*(?:{HAN}\s*){{1,24}}[0-9０-９]{{1,10}}\s*号'
)
FILING_LABEL = re.compile(r'^(?:产品条款文字编码|条款文字编码|备案编号|备案号)\s*[:：]?\s*')
OCR_MIN_CONFIDENCE = .95


@dataclass(frozen=True)
class TermsHomepage:
    termsno: str | None
    attachment_id: str | None
    source_url: str
    content: bytes
    media_type: str


def _normalize_number(raw):
    return re.sub(r'\s+', '', raw.translate(FORMATTING).replace('(', '[').replace(')', ']'))


def normalize_filing_number(raw):
    if isinstance(raw, str) and FILING_NUMBER.fullmatch(raw.strip()):
        return _normalize_number(raw)
    return None


def _label(value):
    return value.strip().rstrip('：:').rstrip() if isinstance(value, str) else None


def _base_fields(section, label):
    if not isinstance(section, dict) or not isinstance(section.get('base'), list):
        return []
    return [(f'base[{index}]', row) for index, row in enumerate(section['base'])
            if isinstance(row, dict) and _label(row.get('name')) == label]


def _disclosure(code, kind, candidates, source, absent_reason):
    evidence = []
    attachments = []
    states = set()
    for field, raw, valid, value in candidates:
        attachment_id = value if valid and value.strip() else None
        state = ('disclosed' if attachment_id else 'not_disclosed') if valid else 'unknown'
        states.add(state)
        evidence.append({**source, 'field': field, 'raw': raw, 'status': state})
        if state == 'disclosed':
            item = {'type': code, 'attachment_id': attachment_id}
            if item not in attachments:
                attachments.append(item)
    if states == {'disclosed'} or states == {'not_disclosed'}:
        status, reason = states.pop(), None
    elif len(states) > 1:
        status, reason = 'unknown', 'conflicting_fields'
    else:
        status, reason = 'unknown', 'field_invalid' if evidence else absent_reason
    return {'status': status, 'reason': reason, 'type': kind, 'attachments': attachments, 'evidence': evidence}


def _disclosures(terms, source):
    result = {}
    candidates = {kind: [] for kind in ATTACHMENT_TYPES.values()}
    files = None
    if isinstance(terms, dict):
        if 'termsfiletype' in terms or 'termsfilename' in terms:
            fields = {key: terms[key] for key in ('termsfiletype', 'termsfilename') if key in terms}
            value = terms.get('termsfilename')
            code = terms.get('termsfiletype')
            valid = code == '03' and isinstance(value, str)
            candidates['clause'].append(('termsVo', fields, valid, value))
        files = terms.get('file')
    if isinstance(files, list):
        for index, row in enumerate(files):
            if not isinstance(row, dict):
                continue
            code, value = row.get('type'), row.get('value')
            by_code = ATTACHMENT_TYPES.get(code) if isinstance(code, str) and code != '03' else None
            by_label = ATTACHMENT_LABELS.get(_label(row.get('name')))
            for kind in dict.fromkeys(filter(None, (by_code, by_label))):
                valid = by_code == kind and by_label in (None, kind) and isinstance(value, str)
                candidates[kind].append((f'termsVo.file[{index}]', row, valid, value))
    for code, kind in ATTACHMENT_TYPES.items():
        absent = 'file_list_missing_or_invalid' if kind != 'clause' and not isinstance(files, list) else 'field_missing'
        result[kind] = _disclosure(code, kind, candidates[kind], source, absent)
    return result


def _has_valid_shape(prod, terms):
    for part in (prod, terms):
        if not isinstance(part, dict) or not isinstance(part.get('base'), list):
            return False
        if any(not isinstance(row, dict) or not isinstance(row.get('name'), str)
               for row in part['base']):
            return False
    files = terms.get('file')
    return isinstance(files, list) and all(isinstance(row, dict) and
        isinstance(row.get('type'), str) and isinstance(row.get('value'), str) for row in files)


def _ocr_lines(image):
    from .numeric_pdf.ocr import get_engine

    engine = get_engine()
    rows, _ = engine(image)
    return [(text, score, polygon) for polygon, text, score in rows], engine.evidence


def _homepage_candidates(lines, method):
    candidates = []
    for text, confidence, polygon in lines:
        match = FILING_NUMBER.fullmatch(FILING_LABEL.sub('', text.strip()))
        if match:
            candidates.append({'raw': match[0], 'normalized': _normalize_number(match[0]),
                               'method': method, 'confidence': confidence, 'raw_line': text,
                               'polygon': polygon})
    return candidates


def _read_homepage(homepage):
    evidence = {'source_url': homepage.source_url, 'attachment_id': homepage.attachment_id,
                'page': 1, 'sha256': hashlib.sha256(homepage.content).hexdigest(),
                'media_type': homepage.media_type}
    try:
        if homepage.media_type == 'application/pdf':
            from pypdf import PdfReader
            from .numeric_pdf.models import ParseConfig
            from .numeric_pdf.ocr import render_page

            page = PdfReader(io.BytesIO(homepage.content)).pages[0]
            rows = [(line, None, None) for line in (page.extract_text() or '').splitlines()]
            candidates = _homepage_candidates(rows, 'native_text')
            if candidates:
                return {**evidence, 'status': 'read', 'method': 'native_text'}, candidates
            image = render_page(page, ParseConfig())
        elif homepage.media_type == 'image/png':
            from PIL import Image

            with Image.open(io.BytesIO(homepage.content), formats=['PNG']) as source:
                image = source.convert('RGB')
        else:
            return {**evidence, 'status': 'failed', 'reason': 'unsupported_media_type'}, []
        with image:
            rows, engine = _ocr_lines(image)
        return {**evidence, 'status': 'read', 'method': 'rapidocr', 'engine': engine}, _homepage_candidates(rows, 'rapidocr')
    except Exception as error:
        reason = str(error).split(':', 1)[0] if isinstance(error, RuntimeError) and str(error).startswith('ocr_') else type(error).__name__
        return {**evidence, 'status': 'failed', 'reason': reason}, []


def inspect_terms_pdf(content, source_url):
    """Read filing evidence from the first page of an official terms PDF."""
    return _filing(None, {}, TermsHomepage(None, None, source_url, content, 'application/pdf'), None)


def _filing(prod, source, homepage, homepage_error):
    fields = _base_fields(prod, '产品条款文字编码')
    structured = []
    for path, row in fields:
        raw = row.get('value')
        structured.append({**source, 'field': f'prodVo.{path}', 'raw': raw, 'raw_field': row,
                           'normalized': normalize_filing_number(raw), 'method': 'structured'})
    home_evidence, home_candidates = _read_homepage(homepage) if homepage else (
        homepage_error or {'status': 'not_read'}, [])
    stable = {entry['normalized'] for entry in structured if entry['normalized']}
    home = {entry['normalized'] for entry in home_candidates if
            entry['confidence'] is None or entry['confidence'] >= OCR_MIN_CONFIDENCE}
    weak = {entry['normalized'] for entry in home_candidates} - home
    if len(stable | home) > 1:
        status = 'conflict'
    elif weak or any(entry['normalized'] is None and entry['raw'] not in (None, '') for entry in structured):
        status = 'unreliable'
    elif stable and home:
        status = 'verified'
    elif home:
        status = 'homepage_only'
    elif stable:
        status = 'structured_only'
    else:
        status = 'missing'
    primary = next((entry for entry in structured if entry['normalized']), None)
    if primary is None:
        primary = next((entry for entry in structured if entry['raw'] not in (None, '')), None)
    if primary is None and len(home) == 1:
        primary = next(entry for entry in home_candidates if entry['normalized'] in home)
    return {'status': status, 'raw': primary['raw'] if primary else None,
            'normalized': primary['normalized'] if primary else None,
            'candidates': structured + home_candidates, 'homepage': home_evidence}


def _result(termsno, payload, *, source_url, fetched_at, previous, homepage=None, homepage_error=None,
            failure=None, request_bound=False):
    if not isinstance(termsno, str) or not termsno.strip():
        raise ValueError('termsno must be a nonempty string')
    if previous is not None and previous['termsno'] != termsno:
        raise ValueError('previous evidence must have the same termsno')
    source = {'source_url': source_url, 'fetched_at': fetched_at}
    if failure:
        status, reason = failure
        payload = None
    elif not isinstance(payload, dict):
        status, reason = 'invalid', 'invalid_detail'
    elif payload.get('termsno', termsno if request_bound else None) != termsno:
        status, reason = 'invalid', 'termsno_mismatch' if 'termsno' in payload else 'termsno_missing'
    else:
        status, reason = 'complete', None
    trusted = payload if status == 'complete' else {}
    prod, terms = trusted.get('prodVo'), trusted.get('termsVo')
    disclosures = _disclosures(terms, source)
    if status == 'complete' and not _has_valid_shape(prod, terms):
        status, reason = 'partial', 'detail_fields_missing_or_invalid'
    elif status == 'complete' and any(
            row['status'] == 'unknown' and row['reason'] != 'field_missing' for row in disclosures.values()):
        status, reason = 'partial', 'disclosure_fields_invalid'
    terms_attachments = disclosures['clause']['attachments']
    if homepage and (homepage.termsno != termsno or disclosures['clause']['status'] != 'disclosed'
                     or len(terms_attachments) != 1 or homepage.attachment_id != terms_attachments[0]['attachment_id']):
        homepage_error = {'status': 'rejected', 'reason': 'homepage_identity_mismatch'}
        homepage = None
    companies = _base_fields(prod, '公司名称')
    company_evidence = [{**source, 'field': f'prodVo.{path}', 'raw': row.get('value'), 'raw_field': row}
                        for path, row in companies]
    names = {}
    for entry in company_evidence:
        raw = entry['raw']
        if isinstance(raw, str) and raw.strip():
            names.setdefault(normalize_text(raw), raw)
    company_status = 'missing' if not names else 'reported' if len(names) == 1 else 'conflict'
    company = {'status': company_status, 'raw': next(iter(names.values())) if len(names) == 1 else None,
               'evidence': company_evidence}
    earlier = previous['effective_disclosures'] if previous else {}
    effective = {kind: earlier[kind] if row['status'] == 'unknown' and kind in earlier
                 and earlier[kind]['status'] != 'unknown' else row
                 for kind, row in disclosures.items()}
    return {'termsno': termsno, 'detail': {**source, 'status': status, 'reason': reason, 'raw': payload},
            'company': company, 'filing': _filing(prod, source, homepage, homepage_error),
            'disclosures': disclosures, 'effective_disclosures': effective}


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def inspect_association_detail(termsno, payload, *, source_url, fetched_at=None, previous=None, homepage=None):
    """Inspect saved evidence. Imported detail must carry the recorded request termsno."""
    return _result(termsno, payload, source_url=source_url, fetched_at=fetched_at, previous=previous,
                   homepage=homepage)


async def collect_association_detail(gateway, termsno, *, verification=None, previous=None, request_timeout=None):
    """Read one record and at most its terms homepage. Return a JSON-ready snapshot."""
    if not isinstance(termsno, str) or not termsno.strip():
        raise ValueError('termsno must be a nonempty string')
    if previous is not None and previous['termsno'] != termsno:
        raise ValueError('previous evidence must have the same termsno')
    try:
        payload = await asyncio.wait_for(gateway.product_detail(termsno, verification=verification), request_timeout)
    except TimeoutError:
        return _result(termsno, None, source_url=gateway.site_url, fetched_at=_now(), previous=previous,
                       failure=('failed', 'timeout'))
    except AssociationGatewayError as error:
        status = {'manual_required': 'manual_required', 'termsno_mismatch': 'invalid',
                  'invalid_response': 'invalid', 'decrypt': 'invalid'}.get(error.kind, 'failed')
        return _result(termsno, None, source_url=gateway.site_url, fetched_at=_now(), previous=previous,
                       failure=(status, error.kind))
    source_url = gateway.product_detail_url(termsno)
    snapshot = _result(termsno, payload, source_url=source_url, fetched_at=_now(),
                       previous=previous, request_bound=True)
    terms = snapshot['disclosures']['clause']
    if terms['status'] != 'disclosed' or len(terms['attachments']) != 1:
        return snapshot
    attachment_id = terms['attachments'][0]['attachment_id']
    try:
        png = await asyncio.wait_for(gateway._terms_homepage(attachment_id), request_timeout)
    except (AssociationGatewayError, TimeoutError) as error:
        reason = error.kind if isinstance(error, AssociationGatewayError) else 'timeout'
        snapshot['filing']['homepage'] = {'status': 'failed', 'reason': reason, 'page': 1,
                                          'source_url': source_url, 'attachment_id': attachment_id}
        return snapshot
    homepage = TermsHomepage(termsno, attachment_id, source_url, png, 'image/png')
    snapshot['filing'] = await asyncio.to_thread(_filing, payload.get('prodVo'),
        {'source_url': source_url, 'fetched_at': snapshot['detail']['fetched_at']}, homepage, None)
    return snapshot
