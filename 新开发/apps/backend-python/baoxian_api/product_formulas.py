"""Store evidence-backed rules against the project's current document associations."""

import hashlib
import json
import re

from .companies import MySQLCompanyService


class FormulaSourceError(ValueError):
    """The submission does not match the trusted reading scope or document state."""


_SNAPSHOT_FIELDS = ('source_sha256', 'layout_version', 'layout_sha256')


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _key(value):
    return hashlib.sha256(_json(value).encode('utf-8')).digest()


def _id(value):
    return type(value) is int and 0 < value < 2**64


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _snapshot(reference):
    return tuple(reference.get(field) for field in _SNAPSHOT_FIELDS)


def _reading_scope(documents):
    if not isinstance(documents, dict) or not documents:
        raise FormulaSourceError('At least one scoped document is required')
    scope = {}
    for document_id, document in documents.items():
        if not _id(document_id) or not isinstance(document, dict):
            raise FormulaSourceError('Invalid scoped document')
        source_sha256, layout_version, layout_sha256 = _snapshot(document)
        if not (_digest(source_sha256) and _text(layout_version) and _digest(layout_sha256)):
            raise FormulaSourceError(f'Invalid layout snapshot for document {document_id}')
        if 'pages' not in document or type(document.get('complete')) is not bool:
            raise FormulaSourceError(f'Missing reading scope for document {document_id}')
        pages = document['pages']
        if pages is not None:
            if not isinstance(pages, (list, tuple)) or not pages or not all(map(_id, pages)):
                raise FormulaSourceError(f'Invalid page scope for document {document_id}')
            pages = sorted(set(pages))
        scope[document_id] = {**document, 'pages': pages}
    return scope


def _formula_payload(formula, scope):
    document_id = formula.get('document_id')
    if not _id(document_id) or document_id not in scope:
        raise FormulaSourceError('Primary document is outside the reading scope')
    topic, title, source_text = (formula.get(field) for field in ('topic', 'title', 'source_text'))
    if not all(map(_text, (topic, title, source_text))) or max(len(topic), len(title)) > 255:
        raise FormulaSourceError('A formula needs a topic, title and source text')
    definition, status = formula.get('definition'), formula.get('review_status')
    if not isinstance(definition, dict) or not _id(definition.get('version')):
        raise FormulaSourceError('A versioned formula definition is required')
    bindings = definition.get('common_formula_bindings', [])
    if not isinstance(bindings, list) or any(
        not isinstance(binding, dict) or not _id(binding.get('version'))
        or not all(_text(binding.get(key)) for key in ('id', 'variant', 'target'))
        or not isinstance(binding.get('inputs'), dict)
        for binding in bindings
    ):
        raise FormulaSourceError('Invalid common formula binding fields')
    if status not in ('supported', 'needs_review'):
        raise FormulaSourceError('Invalid formula review status')

    position = formula.get('source_position')
    if (not isinstance(position, dict) or not _id(position.get('page')) or
            not all(isinstance(position.get(key), dict) and position[key]
                    for key in ('location', 'result_location'))):
        raise FormulaSourceError('Original rule and result locations are required')
    anchor = {key: position[key] for key in ('page', 'location', 'result_location')}
    evidence = formula.get('evidence')
    if not isinstance(evidence, list) or not evidence:
        raise FormulaSourceError('Formula evidence is required')
    has_anchor = False
    for item in evidence:
        if not isinstance(item, dict) or not _id(item.get('document_id')):
            raise FormulaSourceError('Invalid evidence document')
        reference = scope.get(item['document_id'])
        if reference is None or _snapshot(item) != _snapshot(reference):
            raise FormulaSourceError(f'Evidence snapshot mismatch for document {item["document_id"]}')
        page, locator = item.get('page'), item.get('reference')
        if (not _id(page) or (reference['pages'] is not None and page not in reference['pages']) or
                not (_text(locator) or isinstance(locator, dict) and locator) or
                not _text(item.get('quote')) or not _text(item.get('role'))):
            raise FormulaSourceError('Evidence must identify a cited location within the reading scope')
        if item['role'] == 'primary' and item['document_id'] == document_id and page == anchor['page']:
            has_anchor = True
    if not has_anchor:
        raise FormulaSourceError('Primary evidence for the original location is required')
    payload = (topic, title, source_text, _json(definition), _json(evidence), _json(anchor), status)
    return (document_id, _key(anchor)), payload


class MySQLProductFormulaRepository:
    def __init__(self, product_database_url):
        self.database = MySQLCompanyService(product_database_url)

    def save(self, product_id, documents, formulas):
        """Write a batch and return the stable IDs of the submitted formulas.

        The caller supplies a trusted mapping of integer document IDs to source and layout
        hashes, layout version, pages (None means the entire document), and a complete flag.
        Complete means the whole declared reading scope was read. Evidence references use
        layout identifiers, while source_position uses original coordinates or offsets.
        An evidence item may also carry an immutable layout object key for later readback.
        """
        if not _id(product_id):
            raise FormulaSourceError('Invalid product ID')
        scope = _reading_scope(documents)
        complete = all(document['complete'] for document in scope.values())
        document_ids = tuple(sorted(scope))
        scope_key = _key([(document_id, scope[document_id]['pages']) for document_id in document_ids])
        batch = {}
        for formula in formulas:
            if not isinstance(formula, dict):
                raise FormulaSourceError('Invalid formula object')
            key, payload = _formula_payload(formula, scope)
            if batch.setdefault(key, payload) != payload:
                raise FormulaSourceError('Conflicting formulas at the same original location')

        with self.database._connect() as connection, connection.cursor() as cursor:
            connection.begin()
            try:
                self._lock_sources(cursor, product_id, scope, document_ids)
                cursor.execute("""
                    SELECT id,document_id,source_key,scope_key,complete_read
                    FROM product_formula WHERE product_id=%s AND document_id IN %s
                    """, (product_id, document_ids))
                existing = {(row['document_id'], row['source_key']): row for row in cursor.fetchall()}
                saved = []
                for key, payload in batch.items():
                    row = existing.get(key)
                    if row is None or complete or not row['complete_read']:
                        saved.append(self._upsert(cursor, product_id, key, payload, scope_key, complete))
                    else:
                        saved.append(row['id'])
                if complete:
                    obsolete = [row['id'] for key, row in existing.items()
                                if row['scope_key'] == scope_key and key not in batch]
                    if obsolete:
                        cursor.execute('DELETE FROM product_formula WHERE id IN %s', (tuple(obsolete),))
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        return saved

    @staticmethod
    def _lock_sources(cursor, product_id, scope, document_ids):
        # Ingestion locks the same product before changing document versions.
        cursor.execute('SELECT id FROM product WHERE id=%s FOR UPDATE', (product_id,))
        if cursor.fetchone() is None:
            raise FormulaSourceError(f'Product {product_id} does not exist')
        cursor.execute("""
            SELECT id,product_id,sha256,link_status FROM document WHERE id IN %s ORDER BY id FOR UPDATE
            """, (document_ids,))
        sources = {row['id']: row for row in cursor.fetchall()}
        for document_id in document_ids:
            row = sources.get(document_id)
            if row is None or row['product_id'] != product_id:
                raise FormulaSourceError(f'Document {document_id} does not belong to product {product_id}')
            if row['link_status'] != 'current' or row['sha256'] != scope[document_id]['source_sha256']:
                raise FormulaSourceError(f'Document {document_id} is no longer at the submitted version')

    @staticmethod
    def _upsert(cursor, product_id, key, payload, scope_key, complete):
        cursor.execute("""
            INSERT INTO product_formula
                (product_id,document_id,source_key,topic,title,source_text,definition,evidence,
                 source_position,review_status,scope_key,complete_read)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) AS submitted
            ON DUPLICATE KEY UPDATE id=LAST_INSERT_ID(product_formula.id), topic=submitted.topic,
                title=submitted.title, source_text=submitted.source_text, definition=submitted.definition,
                evidence=submitted.evidence, source_position=submitted.source_position,
                review_status=submitted.review_status, scope_key=submitted.scope_key,
                complete_read=submitted.complete_read
            """, (product_id, *key, *payload, scope_key, complete))
        return cursor.lastrowid

    def list_by_product(self, product_id, *, document_id=None, topic=None):
        """Read current rules, or inspect a specific primary document including its history."""
        sql = """
            SELECT f.id,f.product_id,f.document_id,f.topic,f.title,f.source_text,f.definition,f.evidence,
                   f.source_position,f.review_status,f.created_at,f.updated_at
            FROM product_formula f JOIN document d ON d.id=f.document_id AND d.product_id=f.product_id
            WHERE f.product_id=%s
            """
        params = [product_id]
        if document_id is None:
            sql += " AND d.link_status='current'"
        else:
            sql += ' AND f.document_id=%s'
            params.append(document_id)
        if topic is not None:
            sql += ' AND f.topic=%s'
            params.append(topic)
        sql += """
            AND NOT EXISTS (
                SELECT 1 FROM JSON_TABLE(f.evidence, '$[*]' COLUMNS (
                    document_id BIGINT UNSIGNED PATH '$.document_id',
                    source_sha256 VARCHAR(64) PATH '$.source_sha256'
                )) AS citation
                LEFT JOIN document cited ON cited.id=citation.document_id
                    AND cited.product_id=f.product_id AND cited.sha256=citation.source_sha256
            """
        if document_id is None:
            sql += " AND cited.link_status='current'"
        sql += ' WHERE cited.id IS NULL)'
        with self.database._connect() as connection, connection.cursor() as cursor:
            cursor.execute(sql, params)
            # Sort the row IDs in Python so MySQL does not copy large JSON definitions into its sort buffer.
            rows = sorted(cursor.fetchall(), key=lambda row: row['id'])
        for row in rows:
            for field in ('definition', 'evidence', 'source_position'):
                row[field] = json.loads(row[field])
        return rows
