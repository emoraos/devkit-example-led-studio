# File version: 0.3.55
# SPDX-License-Identifier: MIT
"""Exercise legacy and functional imports plus the packaged web boundary."""

import importlib
import socket
import threading
import urllib.request

import pytest


@pytest.mark.parametrize(
    ("previous", "current"),
    [
        ("finnox_client", "connection.client"),
        ("finnox_producer", "lighting.controller"),
        ("soak", "diagnostics.soak"),
        ("soak_evidence", "diagnostics.evidence"),
    ],
)
def test_legacy_modules_resolve_to_same_implementation(monkeypatch, previous, current):
    def fail(*_args, **_kwargs):
        pytest.fail("Import opened a network socket or started a thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail)
        # Intercept the connection APIs without replacing socket's type.
        patch.setattr(socket.socket, "connect", fail)
        patch.setattr(socket.socket, "bind", fail)
        assert importlib.import_module(f"aibox_led.{previous}") is importlib.import_module(
            f"aibox_led.{current}"
        )


def test_public_controller_imports_and_web_assets():
    from aibox_led.connection import FinnoxClient, FinnoxError
    from aibox_led.finnox_client import FinnoxClient as LegacyClient
    from aibox_led.finnox_client import FinnoxError as LegacyError
    from aibox_led.finnox_producer import FinnoxProducer as LegacyProducer
    from aibox_led.lighting import FinnoxProducer, open_lamp
    from aibox_led.web.server import server

    assert (FinnoxClient, FinnoxError, FinnoxProducer) == (LegacyClient, LegacyError, LegacyProducer)
    assert callable(open_lamp)
    with server(object(), 0) as http:
        handler = threading.Thread(target=http.handle_request)
        handler.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{http.server_port}/", timeout=2) as page:
                assert b"<title>LED Studio</title>" in page.read()
        finally:
            handler.join(timeout=3)
        assert not handler.is_alive()


def test_lamp_scope_closes_resources_when_the_caller_raises(monkeypatch):
    from aibox_led.lighting import open_lamp, session

    calls = []

    class Client:
        def __init__(self, path, *, allow_fixture):
            calls.append(("connect", path, allow_fixture))

        def close(self):
            calls.append(("disconnect",))

    class Producer:
        def __init__(self, client, **options):
            self.state = {"selected": {"instance_id": "example-instance", "led": {"stream_id": "stream"}}, "writer_id": "writer",
                          "driver_settings": {"revision": "1", "effective": {"mode": "frame"}}}

        def snapshot(self):
            return self.state

        def start(self, settings, instance, *, settings_revision):
            calls.append(("start", settings["brightness"], instance, settings_revision))
            return self.state

        def frame(self, body):
            calls.append(("frame", body["instance_id"], body["stream_id"], body["sequence"]))

        def close(self):
            calls.append(("producer close",))

    monkeypatch.setattr(session, "FinnoxClient", Client)
    monkeypatch.setattr(session, "FinnoxProducer", Producer)
    with pytest.raises(RuntimeError, match="application error"):
        with open_lamp("app-access.json", "112233445566778899AABBCC") as lamp:
            lamp.frame([255, 100, 0] * 64)
            raise RuntimeError("application error")
    assert calls == [
        ("connect", "app-access.json", False),
        ("start", 255, "example-instance", "1"),
        ("frame", "example-instance", "stream", 0),
        ("producer close",),
        ("disconnect",),
    ]
