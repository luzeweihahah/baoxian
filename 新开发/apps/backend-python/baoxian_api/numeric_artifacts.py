"""Persist validated numeric artifacts with an immutable input layout."""

import asyncio
import json

from .association_layouts import _put_verified_object, _read_verified_object
from .numeric_contract import canonical_json, digest, validate_numeric_publication
from .agent_runtime.numeric_table_model import SCHEMA, observation_count, require_numeric_v2


class NumericTableArtifactRepository:
    """Register normalized tables in the product database and retain their bytes in MinIO."""

    def __init__(self, documents, *, current_only=False):
        self.documents = documents
        self.current_only = current_only

    @staticmethod
    def _key(document_id, source_sha256, payload_sha256):
        return f'numeric-tables/v1/{document_id}/{source_sha256}/{payload_sha256}.json'

    def _check_document(self, cursor, source, document_type, *, lock=True):
        cursor.execute('SELECT product_id,sha256,type,link_status FROM document WHERE id=%s' + (' FOR UPDATE' if lock else ''),
                       (source['document_id'],))
        row = cursor.fetchone()
        expected_type = {'cash_value': 'cash_value_table', 'premium_rate': 'rate_table'}[document_type]
        if row != {'product_id': source['product_id'], 'sha256': source['source_sha256'],
                   'type': expected_type, 'link_status': 'current'}:
            raise ValueError('numeric_document_not_current')

    def _precheck(self, source, document_type):
        with self.documents.product._connect() as connection, connection.cursor() as cursor:
            self._check_document(cursor, source, document_type, lock=False)

    def _register(self, source, layout_key, payload_hash, result):
        with self.documents.product._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            try:
                self._check_document(cursor, source, result['document_type'])
                cursor.execute("""
                    INSERT INTO numeric_table_artifact
                      (product_id,document_id,source_sha256,layout_version,layout_sha256,layout_revision_id,
                       layout_key,payload_sha256,observation_count,unresolved_count)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(id)
                    """, (source['product_id'], source['document_id'], source['source_sha256'], source['layout_version'],
                          source['layout_sha256'], source['layout_revision_id'], layout_key,
                          payload_hash, observation_count(result), len(result['unresolved'])))
                artifact_id = cursor.lastrowid
                connection.commit()
                return artifact_id
            except Exception:
                connection.rollback()
                raise

    async def save(self, source, layout_body, result, *, snapshot=None):
        """Validate before writing, verify content, then register the readable artifact."""
        if result.get('schema') != SCHEMA:
            raise ValueError('numeric_table_v2_required_for_new_publication')
        source = dict(source)
        validate_numeric_publication(source, layout_body, result, snapshot=snapshot)
        payload = canonical_json(result)
        payload_hash = digest(payload)
        document_id, source_hash = source['document_id'], source['source_sha256']
        layout_key = f'numeric-table-layouts/v1/{document_id}/{source_hash}/{source["layout_sha256"]}.json'
        payload_key = self._key(document_id, source_hash, payload_hash)
        await asyncio.to_thread(self._precheck, source, result['document_type'])
        for key, body, sha256, kind in (
            (layout_key, layout_body, source['layout_sha256'], 'numeric_input_layout'),
            (payload_key, payload, payload_hash, 'numeric_table'),
        ):
            await _put_verified_object(self.documents, key, body, sha256, kind)
        return await asyncio.to_thread(self._register, source, layout_key, payload_hash, result)

    async def read(self, product_id, artifact_id, *, include_layout=False):
        """Verify requested object bytes once; numeric-only readers reuse layout identity."""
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
        key = self._key(entry['document_id'], entry['source_sha256'], entry['payload_sha256'])
        body = await _read_verified_object(self.documents, key, entry['payload_sha256'], 'numeric_table')
        result = await asyncio.to_thread(json.loads, body)
        # Registration already checked layout/cell semantics. The object digests
        # bind that result to these bytes, so reads only check catalog consistency.
        require_numeric_v2(result)
        if (result['source_sha256'] != entry['source_sha256']
                or result['version_id'] != entry['layout_revision_id']):
            raise ValueError('numeric_snapshot_mismatch')
        if (entry['observation_count'] != observation_count(result)
                or entry['unresolved_count'] != len(result['unresolved'])):
            raise ValueError('numeric_artifact_count_mismatch')
        if self.current_only:
            expected_type = {'rate_table': 'premium_rate', 'cash_value_table': 'cash_value'}
            if result['document_type'] != expected_type[entry['current_document_type']]:
                raise ValueError('numeric_document_not_current')
        record = {'artifact_id': entry['id'], 'storage_key': key, 'result': result,
                'source': {field: entry[field] for field in (
                    'product_id', 'document_id', 'source_sha256', 'layout_version', 'layout_sha256',
                    'layout_revision_id', 'layout_key', 'payload_sha256',
                )}}
        if include_layout:
            layout = await _read_verified_object(self.documents, entry['layout_key'], entry['layout_sha256'],
                                                 'numeric_input_layout')
            record['layout'] = await asyncio.to_thread(json.loads, layout)
            if (record['layout'].get('document_version_id') != result['document_version_id']
                    or record['layout'].get('source_sha256') != result['source_sha256']):
                raise ValueError('numeric_snapshot_mismatch')
        return record
