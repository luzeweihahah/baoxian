import base64
import json
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlencode

import httpx
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


KEY = b'0d36c68466e06b99'
IV = b'0840e274812143f5'


class AssociationGatewayError(Exception):
    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class AssociationChallenge:
    uuid: str = field(repr=False)
    kind: str
    image: bytes = field(repr=False)


def encrypt_payload(value):
    raw = value.encode('utf-8')
    raw += bytes((-len(raw)) % 16)
    encryptor = Cipher(algorithms.AES(KEY), modes.CBC(IV)).encryptor()
    return base64.b64encode(encryptor.update(raw) + encryptor.finalize()).decode('ascii').replace('+', '_')


def authorization_token():
    return encrypt_payload(str(int(time.time() * 1000)) + ''.join(str(secrets.randbelow(10)) for _ in range(13)))


def decrypt_payload(value):
    decryptor = Cipher(algorithms.AES(KEY), modes.CBC(IV)).decryptor()
    encrypted = base64.b64decode(value.replace('_', '+'))
    return (decryptor.update(encrypted) + decryptor.finalize()).rstrip(b'\0').decode('utf-8')


class AssociationGateway:
    def __init__(self, client, base_url='https://tiaokuan.iachina.cn/sinopipi', site_url='https://tiaokuan.iachina.cn/#/index', timeout=120, authorization_factory=authorization_token):
        self.client = client
        self.base_url = base_url.rstrip('/')
        self.site_url = site_url
        self.timeout = timeout
        self.authorization_factory = authorization_factory

    async def _request(self, method, path, **kwargs):
        try:
            response = await self.client.request(method, self.base_url + path, timeout=self.timeout, **kwargs)
        except httpx.TimeoutException as error:
            raise AssociationGatewayError('timeout', '协会请求超时') from error
        except httpx.RequestError as error:
            raise AssociationGatewayError('network', '协会请求失败') from error
        if not response.is_success:
            raise AssociationGatewayError('http', f'协会接口返回 HTTP {response.status_code}')
        if 'application/json' not in response.headers.get('content-type', ''):
            raise AssociationGatewayError('invalid_response', '协会接口返回的不是 JSON（可能是错误网页）')
        try:
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError('not an object')
        except ValueError as error:
            raise AssociationGatewayError('invalid_response', '协会接口返回无法解析的响应') from error
        if str(body.get('code')) != '200':
            raise AssociationGatewayError('source', f"协会接口返回错误：{body.get('msg', body.get('code'))}")
        return body

    async def list_categories(self):
        body = await self._request('GET', '/syscodeEntity/queryCodeType?codeType=PubNewProdTypeCode', headers={'accept': 'application/json'})
        if not isinstance(body.get('data'), list):
            raise AssociationGatewayError('invalid_response', '协会类别响应缺少 data 数组')
        categories = []
        for row in body['data']:
            if not isinstance(row, dict) or not isinstance(row.get('codeKey'), str) or not isinstance(row.get('value'), str):
                raise AssociationGatewayError('invalid_response', '协会类别项缺少 codeKey 或 value')
            categories.append({'code': row['codeKey'], 'name': row['value']})
        return categories

    async def list_product_page(self, category, page, page_size):
        payload = {key: '' for key in ('insperdtype', 'processnode', 'instype', 'prodpaytype', 'cplbtow', 'cplbthree', 'salestatus', 'cplbfour', 'sjlxone', 'sjlxtow', 'sjlxthree', 'proddesicode', 'prodname', 'inscomname', 'insitemcode', 'filltype', 'specialattri', 'insperd')}
        payload.update({'tagdata': '03', 'cplbone': category, 'prodtypecode': category, 'pageNum': page, 'pageSize': page_size})
        body = await self._request('POST', '/prodtermsinfo/selectConsumerList', headers={'content-type': 'application/json;charset=utf-8', 'accept': 'application/json', 'Authorization': self.authorization_factory()}, json=payload)
        if not isinstance(body.get('data'), str):
            raise AssociationGatewayError('invalid_response', '协会列表响应缺少加密 data')
        try:
            decoded = json.loads(decrypt_payload(body['data']))
        except (ValueError, UnicodeError, TypeError) as error:
            raise AssociationGatewayError('decrypt', '协会列表响应解密失败') from error
        if not isinstance(decoded, dict) or not isinstance(decoded.get('records'), list) or not isinstance(decoded.get('total'), (int, float)) or isinstance(decoded.get('total'), bool):
            raise AssociationGatewayError('invalid_response', '协会列表响应缺少 records 或 total')
        records = []
        for row in decoded['records']:
            if not isinstance(row, dict) or not isinstance(row.get('inscomname'), str) or not isinstance(row.get('prodname'), str):
                raise AssociationGatewayError('invalid_response', '协会列表记录缺少公司名或产品名')
            record = {'companyName': row['inscomname'], 'productName': row['prodname'], 'salesStatusRaw': row['salestatus'] if isinstance(row.get('salestatus'), str) else None}
            if isinstance(row.get('saledate'), str):
                record['saleDateRaw'] = row['saledate']
            if isinstance(row.get('termsno'), str):
                record['recordId'] = row['termsno']
            records.append(record)
        return {'records': records, 'total': decoded['total'], 'sourceUrl': self.site_url}

    def product_detail_url(self, termsno):
        return self.site_url.split('#', 1)[0] + '#/center?' + urlencode({'data': termsno})

    async def request_challenge(self):
        """Request one image for the operator to complete in this session."""
        body = await self._request('GET', '/captcha', headers={'accept': 'application/json'})
        if any(not isinstance(body.get(key), str) or not body[key].strip()
               for key in ('uuid', 'captchaType', 'img')):
            raise AssociationGatewayError('invalid_response', '协会验证码响应缺少必要字段')
        try:
            image = base64.b64decode(body['img'], validate=True)
        except ValueError as error:
            raise AssociationGatewayError('invalid_response', '协会验证码图片编码无效') from error
        return AssociationChallenge(uuid=body['uuid'], kind=body['captchaType'], image=image)

    async def product_detail(self, termsno, *, verification=None):
        """Read the detail after the operator supplies the answer to the site's challenge."""
        if not isinstance(termsno, str) or not termsno.strip():
            raise AssociationGatewayError('invalid_parameter', 'termsno 不能为空')
        if verification is None:
            raise AssociationGatewayError('manual_required', '请在协会查询结果点击详细信息并人工验证')
        required = ('uuid', 'code', 'captchaType')
        if not isinstance(verification, dict) or any(
                not isinstance(verification.get(key), str) or not verification[key].strip() for key in required):
            raise AssociationGatewayError('invalid_parameter', '缺少人工验证所需字段')
        challenge = {key: verification[key] for key in required}
        challenge.update(termsno=termsno, checkCodeFlag=False, codeUrl='')
        await self._request('POST', '/prodtermsinfo/selectDetail', json=challenge,
                            headers={'accept': 'application/json', 'Authorization': self.authorization_factory()})
        body = await self._request('GET', '/salemaintaapply/getHtmlData', params={'termsno': termsno},
                                   headers={'accept': 'application/json', 'Authorization': self.authorization_factory()})
        if not isinstance(body.get('data'), str):
            raise AssociationGatewayError('invalid_response', '协会详情响应缺少加密 data')
        try:
            detail = json.loads(decrypt_payload(body['data']))
        except (ValueError, UnicodeError, TypeError) as error:
            raise AssociationGatewayError('decrypt', '协会详情解密失败') from error
        if not isinstance(detail, dict):
            raise AssociationGatewayError('invalid_response', '协会详情不是对象')
        if 'termsno' in detail and detail['termsno'] != termsno:
            raise AssociationGatewayError('termsno_mismatch', '协会详情的 termsno 与请求不符')
        return detail

    async def _terms_homepage(self, attachment_id):
        """Read only page one of the terms selected from a verified detail."""
        request = json.dumps({'fileType': '03', 'filePath': attachment_id, 'pageSize': 1,
                              'fileName': '', 'fleBasePath': '/cncfds/folder'},
                             separators=(',', ':'), ensure_ascii=False)
        body = await self._request('POST', '/pdf/getPdfPage',
                                   headers={'accept': 'application/json', 'Authorization': self.authorization_factory()},
                                   json={'filename': encrypt_payload(request)})
        if not isinstance(body.get('pdf'), str):
            raise AssociationGatewayError('invalid_response', '协会条款首页响应缺少 pdf 字段')
        try:
            png = base64.b64decode(decrypt_payload(body['pdf']), validate=True)
        except (ValueError, UnicodeError, TypeError) as error:
            raise AssociationGatewayError('decrypt', '协会条款首页解密失败') from error
        if not png.startswith(b'\x89PNG\r\n\x1a\n'):
            raise AssociationGatewayError('invalid_response', '协会条款首页不是 PNG')
        return png


class SourceUnavailableError(Exception):
    code = 'source_unavailable'


class AssociationAdapter:
    def __init__(self, gateway, page_size=10):
        self.gateway = gateway
        self.page_size = page_size

    async def list_categories(self):
        try:
            return await self.gateway.list_categories()
        except Exception as error:
            raise SourceUnavailableError('读取协会分类失败') from error

    async def read_detail(self, termsno, *, verification=None, request_timeout=None):
        from .association_detail import collect_association_detail

        return await collect_association_detail(self.gateway, termsno, verification=verification,
                                                request_timeout=request_timeout)

    async def read_page(self, category, cursor=None):
        page = int(cursor) if cursor is not None else 1
        try:
            source = await self.gateway.list_product_page(category, page, self.page_size)
        except Exception as error:
            raise SourceUnavailableError('读取协会产品列表失败') from error
        fetched_at = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        products = []
        statuses = {'在售': 'on_sale', '停售': 'off_sale', '停用': 'disabled'}
        for record in source['records']:
            raw = record['salesStatusRaw']
            product = {'companyName': record['companyName'], 'productName': record['productName'], 'salesStatus': statuses.get((raw or '').strip(), 'unknown'), 'salesStatusRaw': raw, 'sourceUrl': source['sourceUrl'], 'fetchedAt': fetched_at}
            for source_key, target_key in (('saleDateRaw', 'saleDateRaw'), ('recordId', 'sourceRecordId'), ('officialProductCode', 'officialProductCode'), ('filingNumber', 'filingNumber')):
                if source_key in record:
                    product[target_key] = record[source_key]
            products.append(product)
        result = {'products': products, 'reportedTotal': source['total']}
        if page * self.page_size < source['total']:
            result['nextCursor'] = str(page + 1)
        return result


class RateLimitedAssociationGateway:
    def __init__(self, gateway, limiter, host, interval_ms):
        self.gateway = gateway
        self.limiter = limiter
        self.host = host
        self.interval_ms = interval_ms

    async def list_categories(self):
        await self.limiter.wait(self.host, self.interval_ms())
        return await self.gateway.list_categories()

    async def list_product_page(self, category, page, page_size):
        await self.limiter.wait(self.host, self.interval_ms())
        return await self.gateway.list_product_page(category, page, page_size)

    @property
    def site_url(self):
        return self.gateway.site_url

    def product_detail_url(self, termsno):
        return self.gateway.product_detail_url(termsno)

    async def request_challenge(self):
        await self.limiter.wait(self.host, self.interval_ms())
        return await self.gateway.request_challenge()

    async def product_detail(self, termsno, *, verification=None):
        if verification is not None:
            await self.limiter.wait(self.host, self.interval_ms())
        return await self.gateway.product_detail(termsno, verification=verification)

    async def _terms_homepage(self, attachment_id):
        await self.limiter.wait(self.host, self.interval_ms())
        return await self.gateway._terms_homepage(attachment_id)
