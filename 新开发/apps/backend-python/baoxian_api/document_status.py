def write_official_result(cursor, product_id, kind, status, task_id, reason=None, *, preserve_newer=False):
    if preserve_newer and task_id is not None:
        # Assign task_id last so all guards compare against the existing result.
        updates = """status=IF(task_id > VALUES(task_id),status,VALUES(status)),
            reason=IF(task_id > VALUES(task_id),reason,VALUES(reason)),
            updated_at=IF(task_id > VALUES(task_id),updated_at,UTC_TIMESTAMP()),
            task_id=IF(task_id > VALUES(task_id),task_id,VALUES(task_id))"""
    else:
        updates = 'status=VALUES(status),reason=VALUES(reason),task_id=VALUES(task_id),updated_at=UTC_TIMESTAMP()'
    cursor.execute(
        f"""INSERT INTO product_document_status (product_id,type,status,reason,task_id)
        VALUES (%s,%s,%s,%s,%s)
        ON DUPLICATE KEY UPDATE {updates}""",
        (product_id, kind, status, reason[:512] if reason else None, task_id),
    )
