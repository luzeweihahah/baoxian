"""Persist validated numeric artifacts with an immutable input layout."""

import asyncio
from collections import deque
import json

from .association_layouts import _put_verified_object, _read_verified_object
from .numeric_contract import canonical_json, digest, validate_numeric_publication


class NumericTableArtifactRepository:
    """Register normalized tables in the product database and retain their bytes in MinIO."""

    def __init__(self, documents, *, current_only=False):
        self.documents = documents
        self.current_only = current_only
        self._validated_snapshots = deque(maxlen=32)

    @staticmethod
    def _key(document_id, source_sha256, payload_sha256):
        return f'numeric-tables/v1/{document_id}/{source_sha256}/{payload_sha256}.json'

    def _check_document(self, cursor, source, document_type):
        cursor.execute('SELECT product_id,sha256,type,link_status FROM document WHERE id=%s FOR UPDATE',
                       (source['document_id'],))
        row = cursor.fetchone()
        expected_type = {'cash_value': 'cash_value_table', 'premium_rate': 'rate_table'}[document_type]
        if row != {'product_id': source['product_id'], 'sha256': source['source_sha256'],
                   'type': expected_type, 'link_status': 'current'}:
            raise ValueError('numeric_document_not_current')

    def _register(self, source, layout_key, payload_hash, result, *, check_only=False):
        with self.documents.product._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            try:
                self._check_document(cursor, source, result['document_type'])
                if check_only:
                    connection.rollback()
                    return None
                cursor.execute("""
                    INSERT INTO numeric_table_artifact
                      (product_id,document_id,source_sha256,layout_version,layout_sha256,layout_revision_id,
                       layout_key,payload_sha256,observation_count,unresolved_count)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)
                    """, (source['product_id'], source['document_id'], source['source_sha256'], source['layout_version'],
                          source['layout_sha256'], source['layout_revision_id'], layout_key,
                          payload_hash, len(result['observations']), len(result['unresolved'])))
                artifact_id = cursor.lastrowid
                connection.commit()
                return artifact_id
            except Exception:
                connection.rollback()
                raise

    async def save(self, source, layout_body, result):
        """Validate before writing, verify content, then register the readable artifact."""
        source = dict(source)
        validate_numeric_publication(source, layout_body, result)
        payload = canonical_json(result)
        payload_hash = digest(payload)
        document_id, source_hash = source['document_id'], source['source_sha256']
        layout_key = f'numeric-table-layouts/v1/{document_id}/{source_hash}/{source["layout_sha256"]}.json'
        payload_key = self._key(document_id, source_hash, payload_hash)
        await asyncio.to_thread(self._register, source, layout_key, payload_hash, result, check_only=True)
        for key, body, sha256, kind in (
            (layout_key, layout_body, source['layout_sha256'], 'numeric_input_layout'),
            (payload_key, payload, payload_hash, 'numeric_table'),
        ):
            await _put_verified_object(self.documents, key, body, sha256, kind)
            await _read_verified_object(self.documents, key, sha256, kind)
        return await asyncio.to_thread(self._register, source, layout_key, payload_hash, result)

    async def read(self, product_id, artifact_id, *, include_layout=False):
        """Read a registered artifact, including historical layout and payload verification."""
        if self.current_only:
            sql = """
                SELECT a.*, d.type AS current_document_type
                FROM numeric_table_artifact a JOIN document d
                  ON d.id=a.document_id AND d.product_id=a.product_id AND d.sha256=a.source_sha256
                WHERE a.product_id=%s AND a.id=%s AND d.link_status='current'
                  AND d.mime_type='application/pdf' AND d.type IN ('rate_table', 'cash_value_table')
            """
        else:
            sql = 'SELECT * FROM numeric_table_artifact WHERE product_id=%s AND id=%s'
        rows = await asyncio.to_thread(self.documents._query, self.documents.product, sql, (product_id, artifact_id))
        if not rows:
            return None
        entry = rows[0]
        layout = await _read_verified_object(self.documents, entry['layout_key'], entry['layout_sha256'],
                                             'numeric_input_layout')
        key = self._key(entry['document_id'], entry['source_sha256'], entry['payload_sha256'])
        body = await _read_verified_object(self.documents, key, entry['payload_sha256'], 'numeric_table')
        # Each read checks the catalog and hashes both objects. Only the result
        # of validating those exact bytes against that registration is reusable.
        snapshot = tuple(entry.items())
        result = await asyncio.to_thread(json.loads, body)
        if snapshot not in self._validated_snapshots:
            await asyncio.to_thread(validate_numeric_publication, entry, layout, result)
            if (entry['observation_count'] != len(result['observations'])
                    or entry['unresolved_count'] != len(result['unresolved'])):
                raise ValueError('numeric_artifact_count_mismatch')
            if self.current_only:
                expected_type = {'rate_table': 'premium_rate', 'cash_value_table': 'cash_value'}
                if result['document_type'] != expected_type[entry['current_document_type']]:
                    raise ValueError('numeric_document_not_current')
            self._validated_snapshots.append(snapshot)
        record = {'artifact_id': entry['id'], 'storage_key': key, 'result': result,
                'source': {field: entry[field] for field in (
                    'product_id', 'document_id', 'source_sha256', 'layout_version', 'layout_sha256',
                    'layout_revision_id', 'layout_key', 'payload_sha256',
                )}}
        if include_layout:
            record['layout'] = await asyncio.to_thread(json.loads, layout)
        return record
