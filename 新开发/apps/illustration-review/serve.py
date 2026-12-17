"""Serve the review and its verified archive on this machine."""
import argparse
import logging
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from urllib.parse import urlsplit
import re

from build import APP, OUTPUT
from live import TARGETS, TrialUnavailable, options, run_trial, trial_term


class ReviewHandler(SimpleHTTPRequestHandler):
    def local_host(self):
        return self.headers.get('Host') in {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}

    def json_response(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False, separators=(',', ':'), default=str).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def api(self, route, action):
        if not self.local_host():
            return self.json_response({'message':'该演示仅接受本机访问。'}, 403)
        match = re.fullmatch(r'/api/trial/(\d{1,6})' + route, urlsplit(self.path).path)
        if not match or (product_id := int(match[1])) not in TARGETS:
            return self.json_response({'message':'该产品没有可用的隔离试算登记。'}, 404)
        try:
            result = action(product_id)
        except TrialUnavailable as error:
            return self.json_response({'message':str(error)}, 503)
        except ValueError as error:
            self.log_error('Trial validation failed for %d: %s', product_id, type(error).__name__)
            return self.json_response({'message': '填写的条件未通过校验，请检查年龄、交费和金额。' if hasattr(error,'errors') else str(error)[:200]}, 422)
        except Exception as error:
            self.log_error('Trial unavailable for %d: %s', product_id, type(error).__name__)
            return self.json_response({'message':'无法读取本产品的隔离试算资料，请稍后重试。'}, 503)
        self.json_response(result)

    def do_GET(self):
        if self.path.startswith('/api/trial/'):
            return self.api('/options',options)
        if not self.local_host():
            return self.send_error(403)
        super().do_GET()

    def do_HEAD(self):
        if not self.local_host():
            return self.send_error(403)
        super().do_HEAD()

    def do_POST(self):
        route = '/term' if urlsplit(self.path).path.endswith('/term') else ''
        operation = trial_term if route else run_trial
        def calculate(product_id):
            if self.headers.get_content_type() != 'application/json':
                raise ValueError('试算请求须使用 JSON。')
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length < 4096:
                raise ValueError('试算条件为空或过长。')
            self.connection.settimeout(10)
            return operation(product_id,json.loads(self.rfile.read(length)))
        self.api(route,calculate)

    def translate_path(self, path):
        path = urlsplit(path).path
        if path in ('/', '/index.html', '/app.js', '/style.css'):
            return str(APP / (path.lstrip('/') or 'index.html'))
        if re.fullmatch(r'/(data/(catalog|\d+)\.json|originals/\d+\.pdf)', path):
            current = OUTPUT / 'review-current'
            if path.startswith('/data/') and (current/'catalog.json').is_file():
                return str(current/path.split('/')[-1])
            return str(OUTPUT / path.lstrip('/'))
        return str(APP / '.not-served')

    def end_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-cache')
        super().end_headers()


def main():
    trace = logging.getLogger('illustration')
    trace.setLevel(logging.INFO)
    trace.propagate = False
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter('%(asctime)s %(message)s'))
    trace.addHandler(handler)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    args = parser.parse_args()
    if not (OUTPUT / 'data/catalog.json').is_file():
        parser.error('Generate the snapshot with build.py first.')
    with ThreadingHTTPServer(('127.0.0.1', args.port), ReviewHandler) as server:
        print(f'Local preview http://127.0.0.1:{server.server_port}/', flush=True)
        server.serve_forever()


if __name__ == '__main__':
    main()
