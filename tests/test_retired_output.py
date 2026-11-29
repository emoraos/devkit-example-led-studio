# File version: 0.3.55
# SPDX-License-Identifier: MIT
"""The product still gives legacy diagnostics a clear non-writing result."""

import json
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from aibox_led import FRAME_ONLY_CODE
from aibox_led.connection.client import FinnoxError
from aibox_led.diagnostics import soak
from aibox_led.lighting.controller import FinnoxProducer
from aibox_led.lighting.session import Lamp
from aibox_led.web.server import server


@pytest.mark.parametrize("route", ["usb", "wireless"])
def test_retired_diagnostic_cli_does_not_start_a_run(tmp_path, capfd, route):
    out = tmp_path / "unused"
    with pytest.raises(SystemExit) as denied:
        soak.main(["--uid","A"*24, "--route",route, "--mode","template", "--fps","25",
                   "--out",str(out),"--template-stress","--stress-socket",str(tmp_path/"private.sock")])
    assert denied.value.code == 2 and FRAME_ONLY_CODE in capfd.readouterr().err
    assert not out.exists()


def test_product_help_omits_legacy_pressure_switches(capfd):
    with pytest.raises(SystemExit) as listed:
        soak.main(["--help"])
    assert listed.value.code==0
    text=capfd.readouterr().out
    for flag in ("--stress-socket","--template-stress","--periodic-template-admission","--template-queue"):
        assert flag not in text


def test_legacy_write_endpoints_refuse_without_calling_producer():
    with server(object(),0) as http:
        thread=Thread(target=http.serve_forever,daemon=True)
        thread.start()
        try:
            for endpoint in ("template-stress-start", "template-stress-update", "template-submit", "pulse"):
                request=Request(f"http://127.0.0.1:{http.server_port}/api/{endpoint}",
                                data=b"{}",headers={"Content-Type":"application/json"})
                with pytest.raises(HTTPError) as denied:
                    urlopen(request,timeout=2)
                with denied.value as reply:
                    assert reply.code==409 and json.load(reply)["error"]["code"]==FRAME_ONLY_CODE
        finally:
            http.shutdown()
            thread.join()


def test_retired_python_pressure_methods_return_before_any_io():
    lamp = Lamp(object())
    producer=FinnoxProducer.__new__(FinnoxProducer)
    for call in (
        lambda:lamp.effect("chase", "#11AAEE"),
        lambda:lamp.solid("#11AAEE"),
        lambda:lamp.double_dip(),
        lambda:producer.start({"brightness": 42, "effect": "off"}, "lamp", settings_revision="1"),
        lambda:producer.update({"brightness": 42, "effect": "off"}, "lamp", settings_revision="1"),
        lambda:producer.start({}, "lamp",settings_revision="1",stress_grant={}),
        lambda:producer.update({}, "lamp",settings_revision="1",template_stress=True),
        lambda:producer.submit_template({}, "lamp","writer",1,10),
    ):
        with pytest.raises(FinnoxError) as denied:
            call()
        assert denied.value.code==FRAME_ONLY_CODE
