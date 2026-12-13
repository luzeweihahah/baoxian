"""Read side of the product handoff. No agent, parser, draft repository or writer."""
from hashlib import sha256
import json

from .documents import LayoutStorageError, SavedLayoutNotFoundError, _check_saved_layout

SCHEMA = 'codex-product-release-v1'


def pointer(product_id):
    if type(product_id) is not int or product_id < 1:
        raise ValueError('invalid_product')
    return f'published/v1/{product_id}/current.json'


def object_key(product_id, digest):
    if not isinstance(digest, str) or len(digest) != 64 or set(digest) - set('0123456789abcdef'):
        raise ValueError('invalid_release_digest')
    return f'published/v1/{product_id}/objects/{digest}.json'


def inventory(rows):
    return {str(r['id']): [r['type'], r['sha256']] for r in rows}


async def _object(documents, key, digest=None):
    found = await documents._storage_call(documents.storage.get_if_present, key)
    if found is None:
        raise SavedLayoutNotFoundError(key)
    body = found['body']
    if digest is not None and sha256(body).hexdigest() != digest:
        raise LayoutStorageError('发布对象摘要不匹配')
    return body


async def _active(documents, product_id):
    head = json.loads(await _object(documents, pointer(product_id)))
    digest = head['release']
    release = json.loads(await _object(documents, object_key(product_id, digest), digest))
    rows = await documents._current_layout_documents(product_id)
    if (release['schema'] != SCHEMA or release['product_id'] != product_id
            or not rows or inventory(rows) != release['documents']):
        raise SavedLayoutNotFoundError('edition_changed')
    return release, rows


async def read_text(documents, product_id, document_id, *, with_dividends=False):
    release, rows = await _active(documents, product_id)
    digest = release['texts'].get(str(document_id))
    if not digest:
        raise SavedLayoutNotFoundError(document_id)
    row = next((r for r in rows if r['id'] == document_id), None)
    if row is None:
        raise SavedLayoutNotFoundError(document_id)
    body = await _object(documents, object_key(product_id, digest), digest)
    layout = _check_saved_layout(body, row)
    if layout.get('document_id') != document_id or layout.get('status') not in ('completed','completed_with_warnings'):
        raise LayoutStorageError('未发布完整正文')
    if with_dividends:
        return layout, release.get('dividends', {}).get(str(document_id), {})
    return layout


def prepare_reader(documents, database_url=None, *, include_formulas=True):
    async def read(product_id):
        try:
            release, _ = await _active(documents, product_id)
            digest = release['snapshot']
            result = json.loads(await _object(documents, object_key(product_id, digest), digest))
            if not include_formulas:
                result['formulas'] = []
            return result
        except SavedLayoutNotFoundError as exc:
            missing = exc.args[0] if exc.args else None
            if missing == pointer(product_id):
                reason = '本版产品尚未完成外部 Codex 接入发布'
            elif missing == 'edition_changed':
                reason = '开发发布指针与当前原件或版次不一致'
            else:
                reason = '开发发布指针所引对象缺失'
        except (LayoutStorageError, KeyError, ValueError, TypeError):
            reason = '产品发布数据不可用或完整性校验失败'
        return dict(formulas=[], rates=[], cash_values=[], gaps=[reason])
    return read
