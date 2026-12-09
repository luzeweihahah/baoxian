def has_newer_task(current_task_id, task_id):
    # Crawl task IDs are allocated at creation. A retry keeps the same ID.
    return current_task_id is not None and task_id is not None and current_task_id > task_id


def lock_task_and_check_cancelled(cursor, task_id, *, task_table='crawl_task'):
    if task_id is None:
        return False
    # Keep the task lock through publication, before acquiring product and material locks.
    cursor.execute(f'SELECT status FROM {task_table} WHERE id=%s FOR UPDATE', (task_id,))
    task = cursor.fetchone()
    return task is not None and task['status'] == 'cancelled'


def write_official_result(cursor, product_id, kind, status, task_id, reason=None, *,
                          integration_task_id, insert_only=False):
    # Task-bound callers hold the product lock until commit.
    if has_newer_task(integration_task_id, task_id):
        return
    # Keep the comparison on the original task ID. NULL preserves unbound last-write behavior.
    updates = 'id=id' if insert_only else """
        status=IF(task_id > VALUES(task_id),status,VALUES(status)),
        reason=IF(task_id > VALUES(task_id),reason,VALUES(reason)),
        updated_at=IF(task_id > VALUES(task_id),updated_at,UTC_TIMESTAMP()),
        task_id=IF(task_id > VALUES(task_id),task_id,VALUES(task_id))
    """
    cursor.execute(
        f"""INSERT INTO product_document_status (product_id,type,status,reason,task_id)
        VALUES (%s,%s,%s,%s,%s)
        ON DUPLICATE KEY UPDATE {updates}""",
        (product_id, kind, status, reason[:512] if reason else None, task_id),
    )
