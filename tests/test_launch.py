# File version: 0.3.33
# SPDX-License-Identifier: MIT
"""Exercise the installed producer launcher without a broker or real lamp."""

from contextlib import contextmanager
import sys
from types import SimpleNamespace

import pytest

import launch


@pytest.fixture
def run_launcher(monkeypatch):
    def run(route, elapsed, timeout=None):
        requests = []
        closed = []
        handlers = {}
        clock = iter(elapsed)
        now = next(clock)

        class Client:
            gateway_id = 'fixture'

            def __init__(self, access, **kwargs):
                pass

        class Producer:
            def __init__(self, client, device, *, uid, route, require_real):
                self.route = route

            def close(self):
                closed.append(self.route)

        def handle_request():
            nonlocal now
            assert not closed
            requests.append(now)
            now = next(clock, None)
            if now is None:
                handlers[launch.signal.SIGTERM]()

        @contextmanager
        def server(producer, port):
            assert producer.route == route
            yield SimpleNamespace(server_port=8080, handle_request=handle_request)

        monkeypatch.setattr(launch, 'time', SimpleNamespace(monotonic=lambda: now))
        monkeypatch.setattr(launch.signal, 'signal', handlers.__setitem__)
        monkeypatch.setitem(sys.modules, 'aibox_led.finnox_client',
                            SimpleNamespace(FinnoxClient=Client, FinnoxError=LookupError))
        monkeypatch.setitem(sys.modules, 'aibox_led.finnox_producer',
                            SimpleNamespace(FinnoxProducer=Producer))
        monkeypatch.setitem(sys.modules, 'web_server', SimpleNamespace(server=server))
        argv = ['launch.py', '--access', 'app-access.json', '--device', 'lamp', '--route', route]
        if timeout is not None:
            argv += ['--runtime', str(timeout)]
        monkeypatch.setattr(sys, 'argv', argv)

        assert launch.main() == 0
        assert closed == [route]
        return requests

    return run


@pytest.mark.parametrize('route', ['usb', 'wireless'])
def test_normal_session_survives_one_hour_and_can_reopen(run_launcher, route):
    elapsed = [0, 3599, 3600, 7200]
    assert run_launcher(route, elapsed) == elapsed
    assert run_launcher(route, [0]) == [0]


def test_explicit_runtime_stops_at_deadline(run_launcher):
    assert run_launcher('usb', [0, 9, 10], timeout=10) == [0, 9]
