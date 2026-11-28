import json
from urllib.parse import urlsplit


class ProductDocumentVersions:
    """Apply product document associations through the caller's MySQL transaction."""

    def __init__(self, cursor, product_database):
        self.cursor = cursor
        self.product = f'{product_database}.product'
        self.document = f'{product_database}.document'

    def lock_product(self, product_id):
        self.cursor.execute(f'SELECT * FROM {self.product} WHERE id=%s FOR UPDATE', (product_id,))
        return self.cursor.fetchone()

    def lock_document(self, document_id):
        self.cursor.execute(f'SELECT * FROM {self.document} WHERE id=%s FOR UPDATE', (document_id,))
        return self.cursor.fetchone()

    def _first_receipt(self, document_ids, download_url, kind, digest):
        # Copies retain the receipt's task, timestamp, URL and snapshot key.
        # Resolve their IDs back to the first evidence, even within one second.
        self.cursor.execute(f"""
            SELECT s.fetched_at, MIN(IF(d.id IS NULL, s.id, receipt.id)) AS receipt_id
            FROM document_snapshot s
            JOIN document_snapshot receipt ON receipt.task_id <=> s.task_id
                AND receipt.fetched_at=s.fetched_at AND receipt.snapshot_key=s.snapshot_key
                AND CAST(receipt.download_url AS BINARY)=%s
            LEFT JOIN {self.document} d ON d.id=receipt.document_id AND d.type=%s AND d.sha256=%s
            WHERE s.document_id IN %s AND CAST(s.download_url AS BINARY)=%s
            GROUP BY s.fetched_at ORDER BY s.fetched_at LIMIT 1
            """, (download_url, kind, digest, document_ids, download_url))
        row = self.cursor.fetchone()
        return (row['fetched_at'], row['receipt_id']) if row else None

    def _source_version_changes(self, product_id, kind, download_url, original, existing):
        document_ids = (original['id'],)
        if existing and existing['id'] != original['id']:
            document_ids += (existing['id'],)
        incoming = self._first_receipt(document_ids, download_url, kind, original['sha256'])
        self.cursor.execute(f"""
            SELECT d.id, d.created_at, d.sha256
            FROM {self.document} d
            WHERE d.product_id=%s AND d.type=%s AND d.link_status='current' AND d.sha256<>%s
                AND (CAST(d.download_url AS BINARY)=%s OR EXISTS (
                    SELECT 1 FROM document_snapshot s
                    WHERE s.document_id=d.id AND CAST(s.download_url AS BINARY)=%s
                ))
            """, (product_id, kind, original['sha256'], download_url, download_url))
        obsolete = []
        for peer in self.cursor.fetchall():
            receipt = self._first_receipt((peer['id'],), download_url, kind, peer['sha256'])
            if receipt and incoming:
                newer = receipt > incoming
            else:
                # Legacy rows may predate snapshot retention.
                peer_order = (receipt[0] if receipt else peer['created_at'], peer['id'])
                incoming_order = (incoming[0] if incoming else original['created_at'], original['id'])
                newer = peer_order > incoming_order
            if newer:
                return True, []
            obsolete.append(peer['id'])
        return False, obsolete

    def assign(self, product_id, original, snapshot, candidate, task_id, *, automatic=False):
        # Callers hold the product row lock before reading versions or copying evidence.
        cursor = self.cursor
        kind = candidate['type']
        explicit_history = candidate.get('versionStatus') == 'historical'
        cursor.execute(f'SELECT id,link_status FROM {self.document} WHERE product_id=%s AND type=%s AND sha256=%s',
                       (product_id, kind, original['sha256']))
        existing = cursor.fetchone()
        historical, obsolete = explicit_history, []
        if not explicit_history:
            historical, obsolete = self._source_version_changes(
                product_id, kind, candidate['downloadUrl'], original, existing,
            )
        link_status = 'historical' if historical else 'current'
        official = candidate.get('officialProductUrl')
        actual_id = existing['id'] if existing else None
        if existing:
            # An explicit historical review of identical content keeps its existing status.
            if automatic or (not explicit_history and existing['link_status'] != link_status):
                cursor.execute(f'UPDATE {self.document} SET link_status=%s,updated_at=UTC_TIMESTAMP() WHERE id=%s',
                               (link_status, actual_id))
        elif original['product_id'] is None:
            actual_id = original['id']
            cursor.execute(f'UPDATE {self.document} SET product_id=%s,type=%s,link_status=%s,updated_at=UTC_TIMESTAMP() WHERE id=%s',
                           (product_id, kind, link_status, actual_id))
        else:
            cursor.execute(f"""
                INSERT INTO {self.document}
                    (product_id,type,link_status,sha256,filename,mime_type,size,storage_key,source_url,download_url,page_title)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (product_id, kind, link_status, original['sha256'], original['filename'], original['mime_type'],
                      original['size'], original['storage_key'], official or original['source_url'],
                      candidate['downloadUrl'], candidate['title']))
            actual_id = cursor.lastrowid
        if snapshot and actual_id != original['id']:
            cursor.execute("""
                INSERT INTO document_snapshot (task_id,document_id,product_ids,source_url,download_url,
                    snapshot_key,snapshot_kind,page_title,supporting_text,fetched_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (snapshot['task_id'], actual_id, json.dumps([product_id]), snapshot['source_url'],
                      snapshot['download_url'], snapshot['snapshot_key'], snapshot['snapshot_kind'],
                      snapshot['page_title'], snapshot['supporting_text'], snapshot['fetched_at']))
        if obsolete:
            cursor.execute(f"UPDATE {self.document} SET link_status='historical',updated_at=UTC_TIMESTAMP() WHERE id IN %s",
                           (tuple(obsolete),))
        if not historical and official:
            parsed = urlsplit(official)
            if parsed.scheme and parsed.netloc and (parsed.path not in ('', '/') or parsed.query):
                cursor.execute(f'UPDATE {self.product} SET official_product_url=%s,updated_at=UTC_TIMESTAMP() WHERE id=%s',
                               (official, product_id))
        if not historical:
            cursor.execute("""
                INSERT INTO product_document_status (product_id,type,status,task_id) VALUES (%s,%s,'downloaded',%s)
                ON DUPLICATE KEY UPDATE status='downloaded',reason=NULL,task_id=VALUES(task_id),updated_at=UTC_TIMESTAMP()
                """, (product_id, kind, task_id))
        return link_status
