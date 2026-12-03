"""The insurance conversation's client for the existing crawl task HTTP interface."""

from collections import Counter

import httpx


class ConversationCrawlTasks:
    def __init__(self, origin, token, *, transport=None):
        self.origin = origin
        self.token = token
        self.transport = transport

    @classmethod
    def from_env(cls, env):
        token = env.get('INTERNAL_API_TOKEN', '').strip()
        if not token:
            return None
        host = '[::1]' if env.get('API_HOST', '').strip() == '::1' else '127.0.0.1'
        port = int(env.get('API_PORT', '').strip() or '3001')
        return cls(f'http://{host}:{port}', token)

    def submit(self, company_id, product_ids):
        return self._call('POST', '/api/crawl-tasks', json={
            'type': 'company_documents', 'companyId': company_id, 'productIds': product_ids,
        })

    def get(self, task_id):
        return self._call('GET', f'/api/crawl-tasks/{task_id}')

    def _call(self, method, path, **kwargs):
        try:
            with httpx.Client(base_url=self.origin, headers={'Authorization': f'Bearer {self.token}'},
                              timeout=httpx.Timeout(10.0, connect=3.0), trust_env=False,
                              follow_redirects=False, transport=self.transport) as client:
                response = client.request(method, path, **kwargs)
        except httpx.RequestError:
            return self._unconfirmed(method)

        try:
            payload = response.json()
        except ValueError:
            return self._unconfirmed(method)
        if not isinstance(payload, dict):
            return self._unconfirmed(method)
        if not response.is_success:
            if method == 'POST' and response.status_code >= 500:
                return self._unconfirmed(method)
            return {'code': payload.get('code', 'task_request_failed'),
                    'error': payload.get('message', '采集任务接口请求失败'), 'http_status': response.status_code}
        if type(payload.get('id')) is not int or payload['id'] <= 0 or not isinstance(payload.get('status'), str):
            return self._unconfirmed(method)
        units = payload.get('units', [])
        if not isinstance(units, list) or not all(isinstance(item, dict) and isinstance(item.get('state'), str)
                                                 for item in units):
            return self._unconfirmed(method)
        failed = [item for item in units if item['state'] == 'failed']
        summary = {'task_id': payload['id'], 'status': payload['status'], 'type': payload.get('type'),
                   'read_count': payload.get('readCount'), 'unit_counts': dict(Counter(item['state'] for item in units)),
                   'failed_units': [{'unit_key': item.get('unitKey'), 'reason': item.get('lastError')}
                                    for item in failed[:10]]}
        if payload.get('error'):
            summary['reason'] = payload['error']
        return summary

    @staticmethod
    def _unconfirmed(method):
        if method == 'POST':
            return {'code': 'submission_unconfirmed', 'error': '未能确认任务是否已创建。请先在采集任务页核对，避免重复提交。'}
        return {'code': 'task_unavailable', 'error': '暂时无法读取采集任务。'}
