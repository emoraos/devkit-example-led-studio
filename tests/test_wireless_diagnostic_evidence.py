# File version: 0.3.58
# SPDX-License-Identifier: MIT
"""Exercise the wireless soak producer and its original-result accounting."""

from concurrent.futures import Future
from copy import deepcopy
from io import StringIO
import json
from types import SimpleNamespace
import time

import pytest

from aibox_led.diagnostics import soak


ROUTE = {"kind": "wireless", "uid": "LAMP", "boot": "7", "owner_generation": "8"}
IDENTITY = ("host", "lamp")
OPENED = {
    "service": {"service_instance": IDENTITY[0]},
    "selected": {"uid": "LAMP", "instance_id": IDENTITY[1], "led": {"stream_id": "stream"}},
    "writer_id": "writer", "driver_settings": {"revision": "1", "effective": {"period_us": 20000}},
    "last_command": {"route": ROUTE},
}


@pytest.mark.parametrize("second, error", [
    ("complete", None),
    ("missing", soak.FrameStateUnconfirmed),
    ("stopped", soak.RunError),
    ("new_writer", soak.RunError),
    ("new_stream", soak.RunError),
    ("new_instance", soak.RunError),
])
def test_compact_frame_projection_rechecks_once_without_restarting(monkeypatch, second, error):
    args = SimpleNamespace(mode="frame", route="wireless", fps=50)
    complete = deepcopy(OPENED)
    complete.update(active=True, claimed=True)
    complete["driver_settings"]["effective"]["fps"] = 50
    complete["selected"]["led"].update(mode="frame", on=True,
                                       writer=dict(writer_id="writer", route_preference="wireless"))
    missing = deepcopy(complete)
    for key in ("on", "mode"):
        missing["selected"]["led"].pop(key)
    reply = deepcopy(missing if second == "missing" else complete)
    if second == "stopped":
        reply["selected"]["led"]["on"] = False
    elif second == "new_writer":
        reply["selected"]["led"]["writer"]["writer_id"] = "another"
    elif second == "new_stream":
        reply["selected"]["led"]["stream_id"] = "another"
    elif second == "new_instance":
        reply["selected"]["instance_id"] = "another"
    calls = []

    def call(path):
        calls.append(path)
        return reply

    def check_target(state, _args, identity):
        if soak.state_identity(state) != identity:
            raise soak.RunError("STALE_DEVICE")

    monkeypatch.setattr(soak, "check_target", check_target)
    monkeypatch.setattr(soak, "FRAME_STATE_RECHECK_SECONDS", 0)
    events = StringIO()
    verify = lambda: soak.confirm_active(SimpleNamespace(call=call), missing, args, IDENTITY,
                                         "writer", "stream", events)
    if error:
        with pytest.raises(error, match="OUTPUT_STATE_UNCONFIRMED|OUTPUT_INTERRUPTED|STALE_DEVICE"):
            verify()
    else:
        assert verify() == reply
    assert calls == ["status"]
    records = list(map(json.loads, events.getvalue().splitlines()))
    assert [r["event"] for r in records] == ["frame_state_incomplete", "frame_state_retry"]
    assert set(records[0]["detail"]["missing"]) == {"on", "mode"}


def double_busy(first=20, second=21):
    def refusal(op):
        return {
            "status": "NOT_EXECUTED", "device_accepted": False,
            "device_result": {"code": 1, "stage": "terminal", "detail": soak.WIRELESS_STATUS_UNSENT,
                              "confirmed_applied": False, "physical_output_verified": False},
            "original_operation": {"operation": str(op), "opcode": 130, "boot": "7", "owner_generation": "8"},
        }

    body = {**refusal(second), "device_applied": False, "kind": "status", "route": ROUTE,
            "instance_id": IDENTITY[1], "sample": None,
            "status_read": {"state": "busy", "first_refusal": refusal(first)}}
    return soak.RunError("STATUS BUSY", {"result": {"result": body}})


@pytest.mark.parametrize("field,value", [
    ("first", None), ("route", {"kind": "usb"}), ("owner", "9"),
    ("op", "20"), ("detail", 2), ("sample", {"state": "fault"}),
])
def test_only_original_double_refusal_can_be_a_missing_sample(field, value):
    original = double_busy()
    assert soak.wireless_status_missed(original, IDENTITY, ROUTE)
    modified = deepcopy(original.detail)
    body = modified["result"]["result"]
    if field == "first":
        body["status_read"]["first_refusal"] = value
    elif field in ("owner", "op"):
        body["original_operation"][{"owner": "owner_generation", "op": "operation"}[field]] = value
    elif field == "detail":
        body["device_result"][field] = value
    else:
        body[field] = value
    assert not soak.wireless_status_missed(soak.RunError("bad read", modified), IDENTITY, ROUTE)


@pytest.mark.parametrize(("faults", "stops", "missing"), [
    (["busy"], False, 1),
    (["busy", "busy"], True, 2),
    (["protect"], True, 0),
])
def test_frame_window_keeps_evidence_and_limits_missing_status(monkeypatch, faults, stops, missing):
    args = SimpleNamespace(mode="frame", route="wireless", fps=50, seconds=.22, uid="LAMP")
    report, events, inputs = {}, StringIO(), StringIO()
    calls = []
    baseline = {"status": {}}

    class Studio:
        def call(self, path, body=None):
            assert path == "status"
            return OPENED

    def sample(*_args, **_kwargs):
        calls.append(time.monotonic())
        if faults:
            if faults.pop(0) == "busy":
                raise double_busy()
            raise soak.RunError("BOARD_PROTECTION")
        return baseline

    monkeypatch.setattr(soak, "SAMPLE_NS", 80_000_000)
    monkeypatch.setattr(soak, "MISSED_STATUS_RECHECK_NS", 10_000_000)
    monkeypatch.setattr(soak, "check_active", lambda *_a, **_kw: False)
    monkeypatch.setattr(soak, "check_target", lambda *_a, **_kw: None)
    monkeypatch.setattr(soak, "sample", sample)
    monkeypatch.setattr(soak, "device_stamp", lambda *_: (7, 0))
    monkeypatch.setattr(soak, "verified_output", lambda *_: None)
    monkeypatch.setattr(soak, "output_counter", lambda *_: None)
    monkeypatch.setattr(soak, "read_frame_sample", lambda _, kind, *_a: {"event": kind})
    monkeypatch.setattr(soak, "deltas", lambda *_: {})
    monkeypatch.setattr(soak, "arrival_delta", lambda *_: None)
    monkeypatch.setattr(soak, "send_slot", lambda _s, _settings, _i, _stream, slot, *_a, **_kw:
                        {"accepted": True, "sequence": str(slot), "input_sequence": str(slot)})
    if stops:
        with pytest.raises(soak.RunError, match="STATUS BUSY|BOARD_PROTECTION"):
            soak.run_window(Studio(), args, OPENED, baseline, {}, events, inputs, report)
    else:
        soak.run_window(Studio(), args, OPENED, baseline, {}, events, inputs, report)
        assert report["window"]["source_duration_complete"]
        assert report["source"]["locally_queued"] >= 1
    rejected = [row for line in events.getvalue().splitlines() if (row := json.loads(line))["event"] == "sample_rejected"]
    assert report["status_samples_unconfirmed"] == missing
    assert len(rejected) == max(missing, int(stops))
    if missing:
        assert rejected[0]["detail"] == double_busy().detail
        assert len(calls) >= 2


@pytest.mark.parametrize("stop_accepted", [True, False])
def test_failed_diagnostic_stops_only_original_writer_once(monkeypatch, stop_accepted):
    args = SimpleNamespace(mode="frame", route="wireless", fps=50, uid="LAMP", check=False)
    before = deepcopy(OPENED)
    before.update(writer_id=None, active=False, sdk_version="0.4.0")
    before["selected"]["led"] = {"native": {"backend": "rf_native_owner"}, "template": {"on": False}}
    playing = {**OPENED, "claimed": True, "active": True}
    failed = {"writer_id": "writer", "service_instance": IDENTITY[0], "instance_id": IDENTITY[1],
              "release": {"response": {"result": {"output_stopped": None}}},
              "readback_error": {"code": "WIRELESS_ROUTE_BUSY"}, "writer_readback": {"writer_id": "writer"}}
    successful = {**failed, "release": {"response": {"result": {"output_stopped": True}}},
                  "readback_error": None, "writer_readback": {"writer_id": None}}
    final = {**before, "last_release": successful if stop_accepted else failed}
    report, events, inputs, calls = {}, StringIO(), StringIO(), []
    states = iter((before, playing, final))
    reply = {"status": {"state": "idle", "status_facts": {"powered": False}}}

    class Studio:
        def call(self, path, body=None):
            calls.append((path, body))
            if path == "status":
                return next(states)
            if path == "start":
                return playing
            assert path == "stop"
            if stop_accepted:
                return final
            raise soak.RunError("original STOP not executed", {"original_operation": 42})

    reject = soak.RunError("LED_SETTINGS_NOT_ACTIVE", {"original_request": "old-request"})

    def run_window(*_a, **_kw):
        raise reject

    monkeypatch.setattr(soak, "check_target", lambda *_a: IDENTITY)
    monkeypatch.setattr(soak, "sample", lambda *_a, **_kw: reply)
    monkeypatch.setattr(soak, "device_stamp", lambda *_: (7, 0))
    monkeypatch.setattr(soak, "output_counter", lambda *_: None)
    monkeypatch.setattr(soak, "measurement", lambda _state, _sample, event: {"event": event})
    monkeypatch.setattr(soak, "begin_cleanup", lambda *_: None)
    monkeypatch.setattr(soak, "confirmed_release", lambda *_: stop_accepted)
    monkeypatch.setattr(soak, "run_window", run_window)

    with pytest.raises(soak.RunError) as caught:
        soak.run(Studio(), args, events, inputs, report)
    assert caught.value is reject
    assert [body for path, body in calls if path == "stop"] == [
        {"instance_id": IDENTITY[1], "expected_writer_id": "writer", "engineering_readback": True}
    ]
    assert report["shutdown_confirmed"] is stop_accepted
    assert report.get("shutdown_stop_error") == (None if stop_accepted else "original STOP not executed")
    if stop_accepted:
        assert report["shutdown_user_output_stopped"] is True
        assert report["shutdown_power_off_confirmed"] is None


def test_compact_journal_keeps_recovered_cache_lookup_errors():
    from aibox_led.diagnostics.evidence import compact_input, json_line

    row = {"event": "outcome", "receipt": {"status": "COMPLETED",
           "readback_attempts": [{"reason": "RESPONSE_TIMEOUT"}],
           "response": {"result": {"mcu_admitted": True}}}}
    line = json_line(row)
    assert compact_input(line) == line
