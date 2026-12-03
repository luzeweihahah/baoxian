import asyncio
import os
from pathlib import Path
import socket
import subprocess
import unittest
from uuid import uuid4

import httpx

from test_company_api import test_database_url
from test_product_api import test_crawl_url


class ApiProcessTests(unittest.IsolatedAsyncioTestCase):
    async def start_api(self, redis_url):
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        env = dict(os.environ, INTERNAL_API_TOKEN='test-token', DATABASE_URL=test_database_url(),
                   CRAWL_DATABASE_URL=test_crawl_url(), CRAWL_QUEUE_NAME='python-tdd-' + uuid4().hex,
                   API_HOST='127.0.0.1', API_PORT=str(port), PYTHONIOENCODING='utf-8')
        if redis_url is None:
            env.pop('REDIS_URL', None)
        else:
            env['REDIS_URL'] = redis_url
        process = await asyncio.create_subprocess_exec(
            'node', 'scripts/python-service.mjs', 'api',
            cwd=str(Path(__file__).resolve().parents[3]), env=env, stdout=subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        self.addAsyncCleanup(self.stop_api, process)
        return process, port

    async def stop_api(self, process):
        if process.returncode is not None:
            return
        if os.name == 'nt':
            killer = await asyncio.create_subprocess_exec(
                'taskkill', '/PID', str(process.pid), '/T', '/F', stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
            await killer.wait()
        else:
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 5)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()

    async def test_api_package_entry_requires_redis_url(self):
        process, _ = await self.start_api(None)
        _, stderr = await asyncio.wait_for(process.communicate(), 15)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn('缺少 REDIS_URL', stderr.decode('utf-8', errors='replace'))

    async def test_api_package_entry_runs_reads_without_connecting_to_redis(self):
        connections = []

        def record_connection(_reader, writer):
            connections.append(writer.get_extra_info('peername'))
            writer.close()

        async with await asyncio.start_server(record_connection, '127.0.0.1', 0) as redis_probe:
            redis_port = redis_probe.sockets[0].getsockname()[1]
            process, port = await self.start_api(f'redis://127.0.0.1:{redis_port}/1')
            async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}', timeout=2) as client:
                async def wait_ready():
                    for _ in range(100):
                        if process.returncode is not None:
                            error = await process.stderr.read()
                            raise AssertionError('API 进程提前退出: ' + error.decode(errors='replace'))
                        try:
                            response = await client.get('/health')
                            if response.status_code == 200:
                                return response
                        except httpx.RequestError:
                            pass
                        await asyncio.sleep(.1)
                    raise AssertionError('API 未在限定时间内启动')

                health = await asyncio.wait_for(wait_ready(), 15)
                self.assertEqual(health.json()['status'], 'ok')
                self.assertEqual((await client.get('/api/system')).status_code, 401)
                headers = {'Authorization': 'Bearer test-token'}
                system = await client.get('/api/system', headers=headers)
                self.assertTrue(system.json()['python'])
                products = await client.get('/api/products', headers=headers, params={'limit': 1})
                self.assertEqual(products.status_code, 200)
                self.assertIsInstance(products.json()['items'], list)
                schedules = await client.get('/api/schedules', headers=headers)
                self.assertEqual(schedules.status_code, 200)
            await self.stop_api(process)
            self.assertEqual(connections, [], 'API 启动或只读请求尝试连接 Redis')
