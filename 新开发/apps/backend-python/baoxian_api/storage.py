import asyncio
import io

from minio import Minio
from minio.error import S3Error


class MinioStorage:
    def __init__(self, endpoint, port, use_ssl, access_key, secret_key, bucket):
        self.client = Minio(f'{endpoint}:{port}', access_key=access_key, secret_key=secret_key, secure=use_ssl)
        self.bucket = bucket
        self._ready = False
        self._lock = asyncio.Lock()

    async def _ensure_bucket(self):
        async with self._lock:
            if not self._ready:
                if not await asyncio.to_thread(self.client.bucket_exists, self.bucket):
                    await asyncio.to_thread(self.client.make_bucket, self.bucket)
                self._ready = True

    async def put(self, key, body, content_type):
        await self._ensure_bucket()
        await asyncio.to_thread(self.client.put_object, self.bucket, key, io.BytesIO(body), len(body), content_type=content_type)

    async def put_if_absent(self, key, body, content_type):
        """Atomically create an immutable object without replacing a concurrent write."""
        return await self._put_conditionally(key, body, content_type, 'If-None-Match', '*')

    async def put_if_match(self, key, body, content_type, etag):
        """Replace an object only while it matches the ETag from a read."""
        return await self._put_conditionally(key, body, content_type, 'If-Match', etag)

    async def _put_conditionally(self, key, body, content_type, condition, value):
        await self._ensure_bucket()
        try:
            # minio 7.2.20's public put_object treats conditional headers as user metadata.
            await asyncio.to_thread(self.client._put_object, self.bucket, key, body, {
                'Content-Type': content_type, condition: value,
            })
        except S3Error as error:
            if error.code == 'PreconditionFailed' or (condition == 'If-Match' and error.code == 'NoSuchKey'):
                return False
            raise
        return True

    async def get(self, key):
        return await self._get(key)

    async def get_if_present(self, key):
        """Read an object's bytes and ETag together, or return None for a missing key."""
        try:
            return await self._get(key, include_etag=True)
        except S3Error as error:
            if error.code in ('NoSuchKey', 'NoSuchBucket'):
                return None
            raise

    async def _get(self, key, include_etag=False):
        def read():
            response = self.client.get_object(self.bucket, key)
            try:
                result = {'body': response.read(),
                          'contentType': response.headers.get('Content-Type') or 'application/octet-stream'}
                if include_etag:
                    result['etag'] = response.headers['ETag']
                return result
            finally:
                response.close()
                response.release_conn()
        return await asyncio.to_thread(read)

    def published_ids(self):
        """List pointer keys only. Snapshot content is read only for selected products."""
        from .published_materials import pointer
        result = set()
        try:
            for row in self.client.list_objects(self.bucket, prefix='published/v1/', recursive=True):
                segment = row.object_name.split('/')[2]
                if segment.isdecimal() and int(segment) > 0 and row.object_name == pointer(int(segment)):
                    result.add(int(segment))
        except S3Error as exc:
            if exc.code != 'NoSuchBucket':
                raise
        return result

    async def exists(self, key):
        try:
            await asyncio.to_thread(self.client.stat_object, self.bucket, key)
        except S3Error as error:
            if error.code in ('NoSuchKey', 'NoSuchBucket'):
                return False
            raise
        return True
