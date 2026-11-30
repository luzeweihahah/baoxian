def write_official_result(cursor, product_id, kind, status, task_id, reason=None):
    cursor.execute(
        """INSERT INTO product_document_status (product_id,type,status,reason,task_id)
        VALUES (%s,%s,%s,%s,%s)
        ON DUPLICATE KEY UPDATE status=VALUES(status),reason=VALUES(reason),
            task_id=VALUES(task_id),updated_at=UTC_TIMESTAMP()""",
        (product_id, kind, status, reason[:512] if reason else None, task_id),
    )
