import asyncio

from bullmq import Worker

from .company_refresh import REFRESH_JOB
from .tasks import UPSTREAM_TASK


DIVIDEND_JOB = 'company_dividend_history'


def create_dividend_worker(queue_name, redis_url, acquisition, company_lock):
    async def consume(job, token):
        if job.name != DIVIDEND_JOB:
            raise ValueError(f'不支持的红利队列作业：{job.name}')
        company_id = job.data.get('companyId')
        if type(company_id) is not int or company_id <= 0:
            raise ValueError('红利任务缺少有效的 companyId')
        names = job.data.get('productNames')
        if names is not None and (not isinstance(names, list) or not names
                                  or any(not isinstance(name, str) or not name.strip() for name in names)):
            raise ValueError('红利任务的 productNames 必须为非空名称列表')
        selected = job.data.get('productSelections')
        selections = None
        if selected is not None:
            if (names is not None or not isinstance(selected, list) or not selected
                    or any(not isinstance(item, dict) or not {'productCode', 'reportYear'} <= item.keys()
                           for item in selected)):
                raise ValueError('国寿红利任务须单独指定 productSelections')
            selections = [(item['productCode'], item['reportYear']) for item in selected]
        release = await company_lock.acquire(f'dividend:{company_id}')
        try:
            return await acquisition.process(company_id, names=names, selections=selections)
        finally:
            await release()

    return Worker(queue_name, consume, {'connection': redis_url, 'concurrency': 1})


def create_worker(queue_name, redis_url, tasks, processors, concurrency=1, company_lock=None, refresh_scheduler=None, schedule_service=None, worker_options=None, source_refresh=None):
    async def consume(job, token):
        if job.name == 'task_state_recovery_check':
            await tasks.reconcile_worker_state()
            return
        if job.name == 'association_refresh_check':
            if refresh_scheduler is None:
                raise ValueError('尚未接入协会自动复查')
            await refresh_scheduler.check()
            return
        if job.name == REFRESH_JOB:
            if source_refresh is None:
                raise ValueError('尚未接入公司资料自动更新')
            await source_refresh.enqueue(job.data.get('category'), job.id)
            return
        if job.name == 'scheduled_index':
            names = ('人寿保险', '年金保险', '健康保险', '意外伤害保险', '委托管理业务')
            categories = {f'PubNewProdTypeCode_{index:02d}': name for index, name in enumerate(names)}
            code = job.data.get('categoryCode')
            schedule_id = job.data.get('scheduleId')
            if not isinstance(schedule_id, int) or isinstance(schedule_id, bool) or schedule_id <= 0:
                raise ValueError('定时计划 ID 无效')
            if schedule_service is None:
                raise ValueError('尚未接入定时计划服务')
            if code not in categories:
                raise ValueError(f'定时任务类别不存在：{code}')
            processor = processors.get('association_index')
            if processor is None:
                raise ValueError('尚未接入协会索引任务')
            async def create_task():
                return await tasks.create_index_task({'code': code, 'name': categories[code]}, enqueue=False, queue_job_id=job.id)
            task = await schedule_service.run_if_enabled(schedule_id, code, create_task)
            if task is not None:
                await processor.process(task['id'])
            return
        if job.name != 'association_index':
            raise ValueError(f'不支持的队列作业：{job.name}')
        task_id = job.data.get('taskId')
        if not isinstance(task_id, int) or isinstance(task_id, bool) or task_id <= 0:
            raise ValueError('任务数据缺少有效 taskId')
        task = await asyncio.to_thread(tasks.get, task_id)
        processor = processors.get(task['type'])
        if processor is None:
            raise ValueError(f"尚未接入任务类型：{task['type']}")
        if task['type'] in {'company_documents', UPSTREAM_TASK}:
            company_id = (task.get('scope', {}).get('company') or {}).get('id')
            if not company_id:
                raise ValueError('公司资料任务缺少公司范围')
            if company_lock is None:
                raise ValueError('公司资料任务缺少公司锁')
            release = await company_lock.acquire(company_id)
            try:
                await processor.process(task_id)
            finally:
                await release()
        else:
            await processor.process(task_id)

    options = {'connection': redis_url, 'concurrency': concurrency}
    options.update(worker_options or {})
    return Worker(queue_name, consume, options)
