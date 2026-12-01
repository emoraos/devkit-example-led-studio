# File version: 0.3.65
# SPDX-License-Identifier: MIT
"""Report why the producer ended its writer without changing when it ends it."""

from contextlib import ExitStack
import time
from types import SimpleNamespace

from emoraos_manager import FinnoxError as SDKError

from aibox_led.lighting.controller import FinnoxProducer

UID = "112233445566778899AABBCC"


def device(state="connected"):
    settings = dict(schema="finnox.led.settings/1", state="active", instance_id="i1", revision="5",
                    observed_at_unix_ms="1000", scope=None,
                    effective=dict(mode="frame", fps=25, period_us=40000, reservation={}))
    return dict(id="led_" + UID, uid=UID, instance_id="i1", fixture=True, enabled=True,
                connection={"state": state}, led_settings=settings, led={},
                operations=[{"id": "led.control", "available": True}, {"id": "led.effect", "available": True}],
                led_profile={"id": "finnox.led/1", "available": True, "modes": ["frame"], "frame_available": True})


class Client:
    sdk_version, active_control_api, closed, service_instance = "0.2.19", True, False, "s1"

    def summary(self):
        return dict(generation=1, service_instance="s1", connected=True, online=True)

    def catalog(self):
        return [device()]

    def led(self, target):
        return SimpleNamespace(info=SimpleNamespace(instance_id=target["instance_id"]))

    def refresh_device(self, target):
        return device()

    def forget(self, device_id):
        pass

    def observed(self, *args, **kwargs):
        return None

    def close(self):
        self.closed = True


def holding_writer():
    producer = FinnoxProducer(Client(), "led_" + UID)
    with producer.lock:
        producer._accept_device_read(device(), producer.client.summary())
        released = []
        stack = ExitStack()
        stack.callback(released.append, True)
        producer.control, producer.control_stack = SimpleNamespace(error=None), stack
        producer.control_settings, producer.active = producer._driver_settings(), True
    return producer, released


def test_disconnected_read_reports_connection_loss():
    producer, released = holding_writer()
    try:
        with producer.lock:
            producer._accept_device_read(device("paired"), producer.client.summary())
            assert producer.control is None and not producer.active and released == [True]
            assert producer.last_error["code"] == "LED_CONNECTION_LOST"
    finally:
        producer.close()


def test_slow_status_reads_keep_the_writer_until_the_sdk_ends_it():
    # r2.1 R7: no 3 s status-age stop in Studio; the SDK lease retry (<= 10 s) decides.
    producer, released = holding_writer()
    try:
        with producer.lock:
            producer.settings_read_at = time.monotonic() - 10
        time.sleep(.6)  # More than two maintenance ticks.
        state = producer.snapshot(poll=False)
        assert producer.control is not None and released == []
        assert state["active"] and state["driver_settings"]["revision"] == "5" and state["error"] is None
        with producer.lock:
            producer.control.error = SimpleNamespace(code="LEASE_EXPIRED", reason="续租没有在租约到期前成功",
                                                     request_id=None, result=None)
        until = time.monotonic() + 3
        while producer.control is not None and time.monotonic() < until:
            time.sleep(.05)
        assert producer.control is None and released == [True]
        assert producer.last_error["code"] == "LEASE_EXPIRED"
        # A new start still needs a fresh read: the old one no longer admits.
        assert producer._driver_settings() is None
    finally:
        producer.close()


def test_oversized_device_state_during_renewal_keeps_its_cause_and_stops_original_writer(monkeypatch):
    producer, _ = holding_writer()
    try:
        def stop_original():
            writer = producer.writer_id
            producer._drop_control()
            return {"writer_id": writer}

        monkeypatch.setattr(producer, "_stop_full", stop_original)
        monkeypatch.setattr(producer, "_poll_device", lambda: None)
        with producer.lock:
            producer.device = dict(device(), fixture=False, led={"writer": {"writer_id": "original"}})
            producer.writer_id = "original"
            failure = SDKError("LEASE_EXPIRED", "renewal ended")
            failure.__cause__ = SDKError("RESULT_TOO_LARGE", "device.state overflow without a Result")
            producer.control.error = failure
            producer.control.last_result = None
        until = time.monotonic() + 2
        while producer.control is not None and time.monotonic() < until:
            time.sleep(.02)
        with producer.lock:
            assert not producer.active
            assert producer.last_error["code"] == "LEASE_EXPIRED"
            assert producer.last_error["cause_code"] == "RESULT_TOO_LARGE"
            assert producer.passive_stop["response"]["writer_id"] == "original"
    finally:
        producer.close()
