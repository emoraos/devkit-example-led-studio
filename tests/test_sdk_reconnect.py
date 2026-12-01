# File version: 0.3.66
# SPDX-License-Identifier: MIT
"""LED Studio SDK lifecycle: automatic reconnect, writer ends with the link (D11, D5, D6)."""

from contextlib import ExitStack
import time
from types import SimpleNamespace

import pytest

from aibox_led import sdk_supports
from aibox_led.connection import FinnoxError
from aibox_led.connection.client import adapter_details_pending
from aibox_led.lighting.controller import FinnoxProducer

UID = "112233445566778899AABBCC"


@pytest.mark.parametrize(("case", "waiting"), [
    ("compact", True),
    ("explicit_false", False),
    ("fixture", False),
    ("other_route", False),
    ("other_category", False),
    ("unmarked", False),
])
def test_only_compact_real_led_identity_allows_read_only_selection(case, waiting):
    selected = dict(details_omitted=case != "unmarked", fixture=case == "fixture", enabled=True,
                    category="radar" if case=="other_category" else "light", roles=["actuator"],
                    operations=[dict(id="led.status.get",available=True)],
                    network=dict(access=dict(current_control_path="usb" if case=="other_route" else "wireless")))
    if case == "explicit_false":
        selected["led_profile"] = dict(id="finnox.led/1",live_adapter=False)
    producer = object.__new__(FinnoxProducer)
    producer.route, producer.device, producer.require_real = "wireless", selected, True
    assert producer._waiting_for_route(selected) is waiting
    assert not producer._ready()
    if case == "explicit_false":
        assert not adapter_details_pending(selected)
        with pytest.raises(FinnoxError) as error:
            producer._assert_real()
        assert error.value.code == "LED_LIVE_ADAPTER_UNAVAILABLE"


def device():
    settings = dict(schema="finnox.led.settings/1", state="active", instance_id="i1", revision="5",
                    observed_at_unix_ms="1000", scope=None,
                    effective=dict(mode="frame", fps=25, period_us=40000, reservation={}))
    return dict(id="led_" + UID, uid=UID, instance_id="i1", fixture=True, enabled=True,
                connection={"state": "connected"}, led_settings=settings, led={},
                operations=[{"id": "led.control", "available": True}, {"id": "led.effect", "available": True}],
                led_profile={"id": "finnox.led/1", "available": True, "modes": ["frame"], "frame_available": True})


class Client:
    """SDK behaviour: a lost link keeps generation and service instance."""

    sdk_version, active_control_api, closed, service_instance = "0.4.0", True, False, "s1"

    def __init__(self):
        self.connected, self.online, self.reconnects, self.controls = True, True, 0, 0

    def summary(self):
        return dict(generation=1, service_instance="s1", connected=self.connected,
                    online=self.connected and self.online)

    def active_control(self, *args, **kwargs):
        self.controls += 1
        raise AssertionError("Studio must not acquire control again by itself")

    def reconnect(self):
        self.reconnects += 1

    def catalog(self):
        if not self.connected:
            raise FinnoxError("CONNECTION_LOST", "与 MQTT 服务的连接已断开，SDK 正在自动重连。")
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


def holding_writer(client):
    producer = FinnoxProducer(client, "led_" + UID)
    with producer.lock:
        producer._accept_device_read(device(), client.summary())
        released = []
        stack = ExitStack()
        stack.callback(released.append, True)
        producer.control, producer.control_stack = SimpleNamespace(error=None), stack
        producer.control_settings, producer.active = producer._driver_settings(), True
    return producer, released


def test_link_loss_ends_the_writer_with_its_reason_and_keeps_the_selection():
    client = Client()
    producer, released = holding_writer(client)
    try:
        client.connected = False
        with producer.lock:
            producer._check_epoch()
            assert producer.control is None and not producer.active and released == [True]
            assert producer.last_error["code"] == "LED_CONNECTION_LOST"
            assert producer.selected_identity == (UID, True)
        client.connected = True
        state = producer.snapshot(poll=False)
        assert state["selected"]["uid"] == UID and not state["active"]
    finally:
        producer.close()


def test_refresh_waits_for_the_sdk_reconnect_instead_of_forcing_one():
    client = Client()
    producer = FinnoxProducer(client, "led_" + UID)
    try:
        client.connected = False
        with pytest.raises(FinnoxError) as down:
            producer.refresh()
        assert down.value.code == "CONNECTION_LOST"
        assert client.reconnects == 0
        client.connected = True
        state = producer.refresh()
        assert client.reconnects == 0
        assert state["selected"]["uid"] == UID      # Same service instance: selection kept.
    finally:
        producer.close()


def test_snapshot_reports_only_current_instance_settings_state():
    client = Client()
    producer = FinnoxProducer(client, "led_" + UID)
    try:
        for state in ("requires_validation", "unavailable", "unconfigured"):
            reading = device()
            reading["led_settings"].update(state=state, effective=None)
            with producer.lock:
                producer._accept_device_read(reading, client.summary())
            snapshot = producer.snapshot(poll=False)
            assert snapshot["driver_settings"] is None and snapshot["driver_settings_state"] == state
            assert "led_settings" not in snapshot["selected"]
        reading["led_settings"]["instance_id"] = "retired"
        with producer.lock:
            producer._accept_device_read(reading, client.summary())
        assert producer.snapshot(poll=False)["driver_settings_state"] is None
        client.online = False
        assert producer.snapshot(poll=False)["driver_settings_state"] is None
    finally:
        producer.close()


def test_sdk_connection_lost_is_reported_as_the_lamp_disconnect():
    client = Client()
    producer, released = holding_writer(client)
    try:
        error = SimpleNamespace(code="CONNECTION_LOST", reason="MQTT 连接已断开", request_id=None, result=None)
        with producer.lock:
            producer.control.error = error
        producer.ending.wait(.6)
        assert producer.control is None and released == [True]
        assert producer.last_error["code"] == "LED_CONNECTION_LOST"
    finally:
        producer.close()


def test_coordinate_release_requires_the_paired_sdk_with_session_request_ids():
    assert sdk_supports("0.4.3")
    for invalid in (None, "invalid", "0.3.9", "0.4.2", "0.4.3rc2", "0.4.3rc3",
                    "0.4.3+local", "0.4.3.post1", "0.4.4a1", "0.5.0"):
        assert not sdk_supports(invalid)
    from emoraos_manager._ids import RequestIds  # The SDK numbers every LED Studio write.

    assert RequestIds.valid(RequestIds().next())


def test_short_service_offline_keeps_the_writer_and_holds_frames():
    # r2.1 R7 / D5: the same service instance briefly offline; the SDK retries its renewal.
    client = Client()
    producer, released = holding_writer(client)
    try:
        client.online = False
        time.sleep(.6)
        with producer.lock:
            producer._check_epoch()
        assert producer.control is not None and producer.active and released == []
        assert producer.last_error is None
        receipt = producer.frame({"instance_id": "i1"})
        assert (receipt["accepted"], receipt["reason"]) == (False, "SERVICE_OFFLINE")
        client.online = True
        state = producer.snapshot(poll=False)
        assert state["active"] and state["ready"]
        with producer.lock:
            producer._drop_control()      # The test double has no SDK stop path.
        assert released == [True]
    finally:
        producer.close()


def test_connection_lost_closes_the_original_control_once_and_never_reacquires():
    # r2.1 R7: when the link is back, closing the ended control sends one release
    # with the original lease (idempotent at the Runtime); nothing acquires a new one.
    client = Client()
    producer, released = holding_writer(client)
    try:
        with producer.lock:
            producer.control.error = SimpleNamespace(code="CONNECTION_LOST", reason="MQTT 连接已断开",
                                                     request_id=None, result=None)
        until = time.monotonic() + 3
        while producer.control is not None and time.monotonic() < until:
            time.sleep(.05)
        time.sleep(.3)
        assert released == [True]            # control.close() -> one release of the original lease
        assert client.controls == 0
        assert producer.last_error["code"] == "LED_CONNECTION_LOST" and not producer.active
    finally:
        producer.close()


@pytest.mark.parametrize('scenario, expected', [
    ('absent', 'receiver_unavailable'),
    ('not_ready', 'receiver_unavailable'),
    ('reconnecting', 'receiver_reconnecting'),
    ('other_network', 'different_network'),
    ('matching_network', None),
    ('unknown_network', None),
    ('not_saved', None),
    ('wired', None),
    ('wireless_ready', None),
    ('fixture', None),
    ('explicit_unknown', None),
    ('explicit_null', None),
    ('receiver_only', None),
])
def test_catalog_wireless_blockers_use_current_mode_and_receiver_facts(scenario, expected):
    from emoraos_manager.models import DeviceInfo

    from aibox_led.connection.client import FinnoxClient

    owner = 'A' * 24
    lamp = device()
    lamp.update(fixture=scenario == 'fixture', roles=['actuator'], led_settings=None,
                network=dict(schema='finnox.network.view/1',
                             access=dict(mode='wireless', mode_saved=True, current_control_path='none',
                                         business_ready=False),
                             membership=dict(state='joined', host_uid=owner, network_id='42')))
    host = dict(id='receiver', uid=owner, instance_id='h1', fixture=False,
                roles=['receiver'], enabled=True, connection=dict(state='connected'),
                network=dict(host=dict(uid=owner, network_id='42')))
    access = lamp['network']['access']
    if scenario == 'not_ready':
        host['connection'].update(state='disconnected', reason='gateway_not_ready')
    elif scenario == 'reconnecting':
        host['connection'].update(state='unknown', reason='USB_RECONNECTING')
    elif scenario == 'other_network':
        host['network']['host']['network_id'] = '43'
    elif scenario == 'unknown_network':
        host['network']['host']['network_id'] = None
    elif scenario == 'not_saved':
        access['mode_saved'] = None
    elif scenario == 'wired':
        access['mode'] = 'wired'
    elif scenario == 'wireless_ready':
        access.update(current_control_path='wireless', business_ready=True)
    elif scenario == 'explicit_unknown':
        access['control_block_reason'] = 'unknown'
    elif scenario == 'explicit_null':
        access['control_block_reason'] = None
    elif scenario == 'receiver_only':
        access['wireless_receiver'] = dict(state='unknown', device_id=None)

    inventory = (lamp, host) if scenario in (
        'not_ready', 'reconnecting', 'other_network', 'matching_network', 'unknown_network') else (lamp,)
    client = object.__new__(FinnoxClient)
    client.sdk = SimpleNamespace(devices=lambda: tuple(DeviceInfo(value) for value in inventory))
    result, = client.catalog()
    assert result.get('studio_output_route_blocker') == expected


@pytest.mark.parametrize('mode, path, business_ready, expected', [
    ('wireless', 'none', False, False),
    ('wireless', 'wireless', False, False),
    ('wireless', 'usb', True, False),
    ('wired', 'usb', False, False),
    ('wired', 'usb', True, True),
    ('wireless', 'wireless', True, True),
])
def test_current_route_and_business_readiness_gate_real_control(mode, path, business_ready, expected):
    lamp = device()
    lamp.update(fixture=False, roles=['actuator'],
                network=dict(access=dict(mode=mode, current_control_path=path, business_ready=business_ready,
                                         wireless_receiver=dict(state='ready'), control_block_reason=None)))
    # The old connection and capability facts are positive in every case.
    producer = object.__new__(FinnoxProducer)
    producer.device, producer.route, producer.require_real = lamp, None, False
    assert producer._ready() is expected
