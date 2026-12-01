# File version: 0.3.67
# SPDX-License-Identifier: MIT
"""Loopback browser interface for the independent Finnox LED producer."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sysconfig
from urllib.parse import urlparse

from .. import FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE
from ..connection import FinnoxError

BROWSER_EXIT_CAUSES = {'click', 'hidden', 'pagehide'}


class Handler(SimpleHTTPRequestHandler):
    def _page(self):
        page = self.headers.get('X-Studio-Page')
        if page is not None and not re.fullmatch('[a-f0-9]{32}', page):
            raise ValueError('invalid browser page')
        return page

    def log_request(self, code='-', size='-'):
        # High-rate receipts already go into the soak journal. Avoid waiting
        # for stderr before sending their HTTP responses.
        endpoint = self.command, self.path.partition('?')[0]
        if code == 200 and endpoint == ('POST', '/api/frame'):
            return
        super().log_request(code, size)

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'")
        super().end_headers()

    def _local(self):
        authority = f'127.0.0.1:{self.server.server_port}'
        if self.headers.get('Host') not in {authority, f'localhost:{self.server.server_port}'}:
            self.send_error(403, 'Local producer only')
            return False
        origin = self.headers.get('Origin')
        if origin and origin not in {f'http://{authority}', f'http://localhost:{self.server.server_port}'}:
            self.send_error(403, 'Same-origin requests only')
            return False
        return True

    def _json(self, body, code=200):
        data = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._local():
            return
        url = urlparse(self.path)
        path = url.path
        if path == '/config.json':
            self._json(dict(schema='finnox.led.page/1', gateway_id=self.server.producer.client.gateway_id,
                            transport='finnox-mqtt', api='/api'))
        elif path in {'/api/status', '/api/evidence', '/api/output-timing', '/api/frame-arrivals',
                      '/api/frame-runtime-counts', '/api/frame-display-counts'}:
            try:
                p = self.server.producer
                read = {'/api/status': 'snapshot', '/api/evidence': 'evidence',
                        '/api/output-timing': 'output_timing', '/api/frame-arrivals': 'frame_arrivals'}
                options = {}
                if path == '/api/status' and (page := self._page()):
                    if self.headers.get('X-Studio-Playback-Intent') == 'play':
                        p.browser_heartbeat(page, playing=True)
                    else:
                        p.browser_heartbeat(page)
                    options['browser_page'] = page
                if path == '/api/evidence':
                    options = {'status_only': url.query == 'status_only=1',
                               'periodic_frame': url.query == 'periodic_frame=1'}
                if path in ('/api/frame-runtime-counts', '/api/frame-display-counts'):
                    self._json(p.frame_sample(path[5:].replace('-', '_')))
                else:
                    self._json(getattr(p, read[path])(**options))
            except FinnoxError as e:
                self._json({'error': e.public()}, 409)
            except ValueError:
                self.send_error(400, 'Invalid browser page')
        elif path in {'/api/template-result', '/api/template-admission'}:
            self._json({'error': FinnoxError(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE).public()}, 409)
        elif path.startswith('/api/'):
            self.send_error(404)
        else:
            super().do_GET()

    def do_POST(self):
        if not self._local():
            return
        if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            self.send_error(415, 'application/json required')
            return
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if not 0 < size <= 8192:
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError('object required')
            p = self.server.producer
            path = urlparse(self.path).path
            engineering_readback = body.get('engineering_readback', False)
            if type(engineering_readback) is not bool:
                raise ValueError('engineering_readback must be boolean')
            if path == '/api/catalog':
                result = p.refresh()
            elif path == '/api/select':
                result = p.select(body.get('device_id', ''))
            elif path in {'/api/template-stress-start', '/api/template-stress-update', '/api/template-submit', '/api/pulse'}:
                raise FinnoxError(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE)
            elif path in {'/api/start', '/api/resume', '/api/update'}:
                if (body.get('mode', 'frame') != 'frame'
                        or body.keys() & {'stress_grant', 'stress_writer_id', 'template_stress'}):
                    raise FinnoxError(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE)
                settings = body.get('settings')
                if not isinstance(settings, dict):
                    raise ValueError('settings required')
                if path in {'/api/start', '/api/resume'}:
                    page = self._page()
                    scope = {'browser_page': page} if page else {}
                    if path == '/api/resume':
                        if not page:
                            raise ValueError('browser page required')
                        scope['resume'] = True
                    result = p.start(settings, body.get('instance_id'), settings_revision=body.get('settings_revision'),
                                     engineering_readback=engineering_readback, **scope)
                else:
                    result = p.update(settings, body.get('instance_id'), settings_revision=body.get('settings_revision'),
                                      expected_writer_id=body.get('expected_writer_id'))
            elif path == '/api/stop':
                page = self._page()
                cause = self.headers.get('X-Studio-Exit', 'click')
                if page and cause not in BROWSER_EXIT_CAUSES:
                    raise ValueError('invalid browser exit')
                scope = dict(browser_page=page, browser_cause=cause) if page else {}
                cancel = body.get('cancel_playback')
                if cancel is not None:
                    if not page or not isinstance(cancel, str) or not 0 < len(cancel) <= 128:
                        raise ValueError('invalid playback cancellation')
                    scope['cancel_playback'] = cancel
                result = p.stop(body.get('instance_id'), expected_writer_id=body.get('expected_writer_id'),
                                engineering_readback=engineering_readback, **scope)
            elif path == '/api/shutdown-readback':
                result = p.read_shutdown(body.get('instance_id'))
            elif path == '/api/frame':
                result = p.frame(body)
            else:
                self.send_error(404)
                return
            self._json(result)
        except FinnoxError as error:
            self._json({'error': error.public()}, 409)
        except (ValueError, TypeError):
            self._json({'error': {'code': 'INVALID_REQUEST', 'message': '请求格式或参数不正确'}}, 400)


def server(producer, port, *, directory=None):
    """Return a bound loopback server for a caller-owned lamp producer.

    Args:
        producer: FinnoxProducer that handles requests.
        port: Loopback HTTP port, or 0 for an available port.
        directory: Optional directory containing the browser assets.

    Returns:
        A ThreadingHTTPServer. Close it before closing the producer.
    """
    if directory is None:
        directory = Path(__file__).resolve().parents[3] / 'web/dist'
        if not directory.is_dir():
            directory = Path(sysconfig.get_path('data')) / 'share/aibox-led-studio/web/dist'
    http = ThreadingHTTPServer(('127.0.0.1', port), partial(Handler, directory=str(directory)))
    http.producer = producer
    http.timeout = .2
    http.daemon_threads = False
    return http
