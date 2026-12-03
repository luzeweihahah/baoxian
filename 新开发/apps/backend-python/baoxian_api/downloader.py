import asyncio

import httpx

from .material_archive import ZIP_SIGNATURES


PDF_MAX_BYTES = 20 * 1024 * 1024
RATE_TABLE_MAX_BYTES = 32 * 1024 * 1024
CASH_VALUE_TABLE_MAX_BYTES = 100 * 1024 * 1024
MATERIAL_MAX_BYTES = {
    'rate_table': RATE_TABLE_MAX_BYTES,
    'cash_value_table': CASH_VALUE_TABLE_MAX_BYTES,
}


def _size_failure(max_bytes, *, declared=None, received=None):
    message = f'文件超过大小上限 {max_bytes} 字节'
    result = {'ok': False, 'reason': 'too_large', 'maxBytes': max_bytes}
    if declared is not None:
        result['declaredBytes'] = declared
        message += f'，响应声明 {declared} 字节'
    else:
        result['receivedBytes'] = received
        message += f'，已接收至少 {received} 字节'
    return {**result, 'message': message}


async def download_pdf(url, *, client, timeout_ms=30000, max_bytes=PDF_MAX_BYTES):
    return await _download(url, client, timeout_ms, max_bytes, allow_zip=False)


async def download_official_material(url, *, client, timeout_ms=30000, max_bytes=PDF_MAX_BYTES):
    return await _download(url, client, timeout_ms, max_bytes, allow_zip=True)


async def _download(url, client, timeout_ms, max_bytes, *, allow_zip):
    accept = 'application/pdf,application/octet-stream;q=0.9,*/*;q=0.1'
    if allow_zip:
        accept = 'application/zip,' + accept
    try:
        async with client.stream('GET', url, follow_redirects=True, timeout=timeout_ms / 1000, headers={'accept': accept}) as response:
            if not response.is_success:
                return {'ok': False, 'reason': 'http', 'message': f'HTTP {response.status_code}'}
            content_type = response.headers.get('content-type', '')
            if response.headers.get('content-encoding', 'identity').lower() == 'identity':
                try:
                    declared_bytes = int(response.headers.get('content-length', ''))
                except ValueError:
                    declared_bytes = 0
                if declared_bytes > max_bytes:
                    return _size_failure(max_bytes, declared=declared_bytes)
            chunks, size = [], 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > max_bytes:
                    return _size_failure(max_bytes, received=size)
                chunks.append(chunk)
            body = b''.join(chunks)
            if not body:
                return {'ok': False, 'reason': 'empty', 'message': '响应内容为空'}
            if body.startswith(ZIP_SIGNATURES) and content_type.partition(';')[0].strip().lower() == (
                    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'):
                return {'ok': False, 'reason': 'format', 'contentType': content_type,
                        'message': '官网返回 XLSX 电子表格，当前原件链路支持 PDF 与包含 PDF 的压缩包'}
            if allow_zip and body.startswith(ZIP_SIGNATURES):
                return {'ok': True, 'format': 'zip', 'body': body, 'contentType': 'application/zip',
                        'finalUrl': str(response.url) or url}
            if not body.startswith(b'%PDF-'):
                message = '响应缺少 PDF 魔数' if 'pdf' in content_type.lower() else f"响应不是 PDF：{content_type or '未知类型'}"
                return {'ok': False, 'reason': 'format', 'message': message}
            return {'ok': True, 'body': body, 'contentType': content_type or 'application/pdf', 'finalUrl': str(response.url) or url}
    except asyncio.CancelledError:
        raise
    except httpx.TimeoutException:
        return {'ok': False, 'reason': 'timeout', 'message': '下载超时'}
    except httpx.RequestError as error:
        return {'ok': False, 'reason': 'network', 'message': str(error)}


def material_max_bytes(material_type):
    return MATERIAL_MAX_BYTES.get(material_type, PDF_MAX_BYTES)


async def download_material(download, url, *, retry_attempts=1, request_timeout_ms=30000, material_type=None):
    options = {'timeout_ms': request_timeout_ms}
    maximum = material_max_bytes(material_type)
    if maximum != PDF_MAX_BYTES:
        options['max_bytes'] = maximum
    for _ in range(max(1, retry_attempts)):
        result = await download(url, **options)
        if result['ok'] or result['reason'] in ('cancelled', 'format', 'empty', 'too_large'):
            break
    return result
