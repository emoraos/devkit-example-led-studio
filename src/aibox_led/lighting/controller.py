# File version: 0.3.68
# SPDX-License-Identifier: MIT
"""Control LED Module frames and output ownership through Finnox."""
from __future__ import annotations

import copy
from contextlib import ExitStack
from dataclasses import dataclass
import json
import sys
import threading
import time

from .. import FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE, LED_SETTINGS_SCHEMA, active_driver_settings, unsigned
from ..connection.client import (ADAPTER_DETAILS_MESSAGE, ADAPTER_DETAILS_PENDING, FinnoxError,
                                 adapter_details_pending, confirmed_control_route, has_wireless_route_status,
                                 invoke, is_real_lamp, result_receipt, wireless_binding)


RELEASE_READBACK_SECONDS = 7
SETTINGS_READ_MAX_AGE = 3
STATUS_READ_SECONDS = 3
STATUS_RETRY_MIN_DELAY = .04
BROWSER_TIMEOUT_SECONDS = 8
WIRELESS_RESUME_SECONDS = 15
RECOVERY_PHASES = {
    'waiting_for_route': ('pending_safety', WIRELESS_RESUME_SECONDS),
    'revalidating': ('pending_settings', 8),
    'ready_window': ('ready', 3),
}
WIRELESS_RESUME_LIMIT = sum(seconds for _, seconds in RECOVERY_PHASES.values())


@dataclass
class BrowserPlayback:
    page: str
    service: str
    instance: str
    writer: str
    token: str
    binding: tuple[str, ...]
    fps: int
    seen: float
    armed: bool = False
    until: float | None = None
    stream: str | None = None
    limit: float | None = None
    initial_expiry_ms: int = 0
    recovery_id: str | None = None
    recovery_phase: str | None = None
    recovery_instance: str | None = None
    recovery_expiry_ms: int = 0
    play_seen: float | None = None

    transport: str = 'wireless'

    @property
    def loss_cause(self):
        return 'usb_disconnected' if self.transport == 'usb' else 'rf_link_lost'

    def continuous_play(self, now):
        return self.play_seen is not None and 0 <= now - self.play_seen < BROWSER_TIMEOUT_SECONDS
RETIRED_ROUTE_ERRORS = {'LED_ROUTE_CHANGED', 'LED_ROUTE_UNAVAILABLE', 'STALE_DEVICE',
                        'REAL_DEVICE_UNAVAILABLE', 'LED_LIVE_ADAPTER_UNAVAILABLE', 'CAPABILITY_UNAVAILABLE'}
REDISCOVER_ERRORS = RETIRED_ROUTE_ERRORS | {'DEVICE_NOT_FOUND', 'DEVICE_UNAVAILABLE', 'AMBIGUOUS_UID'}


def playback_binding(device, transport):
    if transport == 'usb':
        boot = unsigned((device.get('driver_identity') or {}).get('boot'))
        if device.get('uid') and boot:
            return (str(device['uid']), 'usb', str(boot))
        return None
    return wireless_binding((device.get('network') or {}).get('wireless_route') or {})


def device_identity(device):
    return (str(device.get('uid') or '').upper(), device.get('fixture'))


def with_frame_observation(led, event):
    current, reported = led.get('template') or {}, event.get('template') or {}
    writer, reporting_writer = current.get('writer') or {}, reported.get('writer') or {}
    if not (current.get('mode') == reported.get('mode') == 'frame'
            and current.get('stream_id') and current['stream_id'] == reported.get('stream_id')
            and writer.get('writer_id') and writer['writer_id'] == reporting_writer.get('writer_id')):
        return led
    view = current.copy()
    if 'counters' not in view and 'counters' in reported:
        view['counters'] = reported['counters']
    frame, full_frame = current.get('last_frame') or {}, reported.get('last_frame') or {}
    if (current.get('physical_output_verified') is True
            and reported.get('physical_output_verified') is True
            and full_frame.get('physical_output_verified') is True
            and (not frame or (frame.get('sequence'), frame.get('expires_at_unix_ms')) ==
                 (full_frame.get('sequence'), full_frame.get('expires_at_unix_ms')))
            and unsigned(full_frame.get('expires_at_unix_ms')) > time.time_ns() // 1_000_000):
        view.update(last_frame=full_frame, last_verified_output=reported.get('last_verified_output'))
    return {**led, 'template': view}


def available_operations(device):
    return {op.get('id') for op in device.get('operations', ()) if op.get('available') is True}


def frame_available(device):
    profile = device.get('led_profile') or {}
    fixture = device.get('fixture') is True
    modes = profile.get('modes', ('frame',) if fixture else ()) or ()
    return (profile.get('id') == 'finnox.led/1' and profile.get('available') is True
            and (fixture or profile.get('live_adapter') is True) and 'led.control' in available_operations(device)
            and 'frame' in modes and profile.get('frame_available', fixture) is True)


def playback_recovery(network):
    evidence = network.get('playback_recovery')
    return evidence if isinstance(evidence, dict) else {}


def browser_device(device):
    view = {key: value for key, value in device.items() if key != 'led_settings'}
    profile = view.get('led_profile')
    if profile:
        view['led_profile'] = {key: value for key, value in profile.items()
                               if key not in {'effects', 'local_effects', 'pulse_available',
                                              'periodic_template_admission', 'parameter_update_rates_hz'}
                               and not key.startswith('template_')}
        if 'modes' in profile:
            view['led_profile']['modes'] = [mode for mode in (profile['modes'] or ()) if mode == 'frame']
    if 'operations' in view:
        view['operations'] = [op for op in view['operations'] if not (op.get('id') or '').startswith(
            ('led.effect', 'led.pulse', 'led.template'))]
    return view


def retired_settings(device):
    settings = device.get('led_settings')
    if not isinstance(settings, dict) or settings.get('schema') != LED_SETTINGS_SCHEMA or settings.get('instance_id') != device.get('instance_id'):
        return False
    effective = settings.get('effective')
    if settings.get('state') == 'active' and isinstance(effective, dict):
        return effective.get('mode') == 'effect'
    draft = settings.get('draft')
    return (settings.get('reason') in {FRAME_ONLY_CODE, 'LED_WIRELESS_LOCAL_EFFECT_PAUSED'}
            or (settings.get('draft_saved') is True and isinstance(draft, dict) and draft.get('mode') == 'effect'))


def _validate_frame(rgb):
    if not isinstance(rgb, list) or len(rgb) != 192 or any(
        type(value) is not int or not 0 <= value <= 255 for value in rgb
    ):
        raise FinnoxError('INVALID_FRAME', '画面需要192个0–255 RGB整数')


def retired_wireless_read(error, prior):
    if error['code'] in RETIRED_ROUTE_ERRORS:
        return True
    body = ((error.get('result') or {}).get('result') or {})
    route, original = body.get('route') or {}, body.get('original_operation') or {}
    # The original status operation can return Malformed before the service
    # has removed its retired route from the catalog (field original 624).
    return (body.get('kind') == 'status' and (body.get('device_result') or {}).get('code') == 3
            and route.get('kind') == 'wireless' and route.get('uid') == prior['uid']
            and str(original.get('boot')) == str(prior['target_boot'])
            and str(original.get('owner_generation')) == str(prior['rf_peer_epoch']))


def retired_route_rejection(error):
    response = error.result or {}
    rejected = response.get('error') or {}
    body = response.get('result') or {}
    return (response.get('status') == 'REJECTED' and not body.get('original_operation')
            and (rejected.get('code') == 'LED_ROUTE_CHANGED'
                 or (rejected.get('code') == 'OPERATION_REJECTED' and rejected.get('message') == 'LED_ROUTE_CHANGED')
                 or (rejected.get('code') == 'OPERATION_REJECTED' and error.code == 'LED_ROUTE_CHANGED')))


def shutdown_projection(target, led):
    raw = (led.get('template') or {}).get('shutdown')
    if (target.get('fixture') is not False or not isinstance(raw, dict)
            or raw.get('reason') != 'LED_ROUTE_CHANGED' or not isinstance(raw.get('status'), str)
            or not unsigned(raw.get('route_lost_at_unix_ms')) or not unsigned(raw.get('target_boot'))):
        return None
    if raw['status'] == 'NOT_SENT' and raw.get('original_operation') is not None:
        return None
    native = led.get('native') or {}
    boot = unsigned((native.get('device_time') or {}).get('boot'))
    current = raw.get('current_power_on')
    fresh = (type(current) is bool and native.get('status_valid') is True and boot == unsigned(raw['target_boot'])
             and (native.get('status_facts') or {}).get('powered') is current
             and unsigned(raw.get('power_observed_at_unix_ms')) > unsigned(raw['route_lost_at_unix_ms'])
             and unsigned(native.get('status_observed_at_unix_ms')) == unsigned(raw.get('power_observed_at_unix_ms')))
    return {**raw, 'current_power_on':current if fresh else None}


class FinnoxProducer:
    """Hold one LED Module selection and its output lease for a Python or web caller.

    Call close() after use to stop the current output, end lease maintenance
    and close the supplied client. If construction fails, close the client
    in the caller. Driver mode and rate come from EmoraOS Dev Kit Manager.
    """

    def __init__(self, client, device_id=None, *, uid=None, route=None, require_real=False,
                 allow_waiting_route=False):
        """Discover lamps and optionally select one before starting maintenance.

        Args:
            client: Connected FinnoxClient with operator scope.
            device_id: Finnox inventory ID of the target device.
            uid: Full 24-hex hardware UID. When present it selects the device.
            route: Optional required current route, "usb" or "wireless".
            require_real: Require a specific live device and disallow fixtures.
            allow_waiting_route: Let the browser select a known LED Module without live control
                while an automatic route is unavailable.

        Raises:
            FinnoxError: Discovery fails or the requested target is unavailable.
        """
        self.client = client
        self.lock = threading.RLock()
        self.devices = []
        self.device = None
        self.selected_identity = None
        self.reattaching = False
        self.require_real = require_real
        self.allow_waiting_route = allow_waiting_route
        self.required_uid = uid.upper() if require_real and uid else None
        self.route = route
        self.active = False
        self.settings = None
        self.last_result = None
        self.last_command = None
        self.last_release = None
        self.route_shutdown = None
        self.control_started_ms = 0
        self.last_error = None
        self.passive_stop = None
        service = client.summary()
        self.generation, self.service_instance = service["generation"], service["service_instance"]
        self.last_poll = 0
        self.polling = False
        self.selection = 0
        self.settings_read_at = None
        self.latest_driver_settings = None
        self.control_settings = None
        self.writer_id = None
        self.control = None
        self.control_stack = None
        self.browser_page = None
        self.browser_seen = None
        self.browser_playback = None
        self.browser_exit = None
        self.frame_sequence = -1
        self.sent = self.skipped = 0
        self.ending = threading.Event()
        self.refresh()
        if uid:
            matches = [d for d in self.devices if str(d.get('uid', '')).lower() == uid.lower()]
            if len(matches) != 1:
                raise FinnoxError('REAL_DEVICE_NOT_DISCOVERED',
                    f'Finnox 目录尚未提供唯一对应 UID {uid} 的 LED Module。请检查当前设备和连接。')
            device_id = matches[0]['id']
        if device_id:
            self.select(device_id)
        if self.require_real and not (self.allow_waiting_route and self._waiting_for_route(self.device or {})):
            self._assert_real()
        self.maintenance = threading.Thread(target=self._maintain, name='finnox-led-lease', daemon=True)
        self.maintenance.start()

    def _error(self, code, message):
        raise FinnoxError(code, message)

    def _check_epoch(self):
        service = self.client.summary()
        if (not service["connected"] or not service["online"]
                or (service["generation"], service["service_instance"]) != (self.generation, self.service_instance)):
            self.browser_playback = None
        if (service["generation"], service["service_instance"]) != (self.generation, self.service_instance):
            self.active = False
            self.device = None
            self.selected_identity = None
            self.reattaching = False
            self.selection += 1
            self.settings_read_at = self.latest_driver_settings = None
            self._drop_control()
            self.passive_stop = None
            self.generation = service["generation"]
            self.service_instance = service["service_instance"]
            self.last_error = {"code": "STALE_SERVICE", "message": "Finnox 服务连接已改变，请刷新目录并重新选择设备"}
        elif not service["connected"]:
            self.settings_read_at = None
            if self.control is not None:
                # D11: output ends with the connection and is never started again
                # by itself. The selection stays; the SDK reconnects on its own.
                self.last_error = self._connection_lost()
            self.active = False
            self._drop_control()
        elif not service["online"] and self.control is None:
            self.settings_read_at = None
        # R7/D5: a same-instance service offline keeps an active writer. The SDK
        # retries its renewal (up to 10 s, within the lease) and ends the control
        # with LEASE_EXPIRED or RENEW_FAILED if the service does not come back.
        return service

    @staticmethod
    def _connection_lost():
        return {'code': 'LED_CONNECTION_LOST', 'message': 'LED Module 连接已中断，画面发送已停止。请确认上一会话已关断后再开始输出。'}

    def refresh(self):
        with self.lock:
            self._check_epoch()
            # The SDK reconnects by itself (D11) and keeps this service's objects.
            # Forcing a reconnect here would retire them and the selection.
            self._refresh_selection(self.client.catalog())
            if (self.last_error or {}).get('code') == 'STALE_SERVICE':
                # This explicit refresh is the step STALE_SERVICE asked for.
                self.last_error = None
            self.last_poll = 0
        return self.snapshot()

    def _refresh_selection(self, devices, *, stale=False):
        self.devices = devices
        if self.selected_identity is None:
            return
        matches = [d for d in devices if device_identity(d) == self.selected_identity]
        current = matches[0] if len(matches) == 1 else None
        previous = self.device
        if current:
            self._observe_route_shutdown(current, current.get('led') or {}, previous=previous)
        if previous and (stale or not current or (previous['id'], previous['instance_id']) !=
                         (current['id'], current['instance_id']) or not self._matches_route(current)):
            self.active = False
            self.reattaching = True
            self.selection += 1
            self.settings_read_at = self.latest_driver_settings = None
            self.settings = self.last_result = self.last_command = None
            self._drop_control()
            self.client.forget(previous['id'])
            self.device = current
        elif previous is None or self._waiting_for_route(previous):
            self.device = current

    def select(self, device_id):
        """Select an inventory device ID and return the resulting snapshot."""
        with self.lock:
            self._check_epoch()
            target = next((d for d in self.devices if d["id"] == device_id), None)
            if target is None:
                self._error("DEVICE_NOT_FOUND", "请按 Finnox 目录中的完整设备标识选择 LED Module")
            if self.required_uid and str(target.get('uid', '')).upper() != self.required_uid:
                self._error('WRONG_DEVICE', '此 LED Studio 会话固定使用启动时指定的完整 LED Module UID')
            if self.active:
                self._error("OUTPUT_ACTIVE", "请先停止当前 LED Module 输出，再切换设备")
            previous, self.device = self.device, copy.deepcopy(target)
            try:
                waiting = self._waiting_for_route(target)
                if self.require_real and not (self.allow_waiting_route and waiting):
                    self._assert_real()
                if not waiting:
                    self.client.led(target)
            except FinnoxError:
                self.device = previous
                raise
            if (self.route_shutdown or {}).get('uid') != target.get('uid'):
                self.route_shutdown = None
                self.control_started_ms = 0
            self.selection += 1
            self.browser_playback = None
            self._drop_control()
            self.selected_identity = device_identity(target)
            self.reattaching = False
            self.settings = self.last_result = self.last_command = self.last_error = None
            self.last_release = None
            self.passive_stop = None
            self.last_poll = 0
            self.settings_read_at = self.latest_driver_settings = None
            self._observe_route_shutdown(target, target.get('led') or {})
        return self.snapshot()

    def _poll_device(self):
        with self.lock:
            service = self._check_epoch()
            if (self.polling or self.selected_identity is None or not service["connected"] or not service["online"]
                    or time.monotonic() - self.last_poll < 1):
                return
            previous, selection = self.device, self.selection
            self.polling = True
            self.last_poll = time.monotonic()
            started = self.last_poll
        reading_catalog = previous is None or (self._waiting_for_route(previous)
                                               and not adapter_details_pending(previous))
        try:
            if reading_catalog:
                devices = self.client.catalog()
                with self.lock:
                    self._check_epoch()
                    if self.selection == selection and self.device is previous:
                        self._refresh_selection(devices)
                        if self._ready() and frame_available(self.device):
                            self.last_poll = 0
                return
            observed = self.client.refresh_device(previous)
            self._check_device_read(previous, observed)
        except FinnoxError as error:
            with self.lock:
                self._check_epoch()
                if self.selection != selection or (self.settings_read_at or 0) > started:
                    return
                self.settings_read_at = None
                if self._passive_reply_fault(error):
                    self._stop_for_passive_fault(error)
                    return  # Keep the known SDK handle for native status reads.
                missing = error.code == 'OPERATION_REJECTED' and str(error) == 'Device not found'
                if not reading_catalog and (missing or error.code in REDISCOVER_ERRORS or retired_route_rejection(error)):
                    try:
                        devices = self.client.catalog()
                    except FinnoxError:
                        devices = []
                    self._refresh_selection(devices, stale=True)
                    return
                self.active = False
                self.last_error = error.public()
                self._drop_control()
                if previous:
                    self.device = {key: value for key, value in previous.items()
                                   if key != 'studio_output_route_blocker'}
                    self.client.forget(previous['id'])
        else:
            with self.lock:
                service = self._check_epoch()
                # A command response, new route or new selection may have
                # arrived while the status read was in progress.
                if self.selection != selection or (self.settings_read_at or 0) > started:
                    return
                was_ready = self._ready()
                self._observe_route_shutdown(observed, observed.get('led') or {}, previous=previous)
                raced_command = self.device is not previous
                if raced_command:
                    observed = {**observed, 'led': self.device.get('led', {})}
                self._accept_device_read(observed, service)
                writer = ((observed.get('led') or {}).get('writer') or {}).get('writer_id')
                if not self._ready() or (self.control and not raced_command and writer != self.writer_id):
                    self.active = False
                    self._drop_control()
                if not self._ready() and was_ready:
                    self.reattaching = True
                    self.latest_driver_settings = None
                    self.settings = self.last_result = self.last_command = None
                if self._ready() and self.reattaching and not self.control:
                    self.last_error = None
        finally:
            with self.lock:
                self.polling = False

    def _check_device_read(self, target, observed):
        if (not target or device_identity(target) != device_identity(observed)
                or (target['id'], target['instance_id']) != (observed['id'], observed['instance_id'])):
            self._error('STALE_DEVICE', '设备连接实例已变化')

    def _accept_device_read(self, observed, service):
        self._check_device_read(self.device, observed)
        self.device = observed
        current = active_driver_settings(observed)
        if current and not frame_available(observed):
            current = None
        previous = self.latest_driver_settings
        self.settings_read_at = None
        if (current and service['connected'] and service['online']
                and (not previous or (unsigned(current['revision']) >= unsigned(previous['revision'])
                    and unsigned(current['observed_at_unix_ms']) >= unsigned(previous['observed_at_unix_ms'])
                    and (current['revision'] != previous['revision'] or current == previous)))):
            self.latest_driver_settings = current
            self.settings_read_at = time.monotonic()
        if self.control and self._driver_settings() != self.control_settings:
            self.active = False
            self._drop_control()
            self.last_error = self._dropped_writer_reason()
        self._accept_playback_phase(observed)

    def _dropped_writer_reason(self):
        # A read showed the lamp without a connection, or other driver settings.
        if not self._ready():
            return self._connection_lost()
        return {'code': 'LED_SETTINGS_CHANGED', 'message': '驱动设置已失效或改变，请重新开始输出'}

    def _driver_settings(self):
        """Settings of the last valid device read; None once a read invalidated them.

        A read older than SETTINGS_READ_MAX_AGE still counts while a live writer
        holds these settings: a slow status read no longer ends output (r2.1 R7);
        the SDK lease retry decides that. Starting output needs a fresh read.
        """
        if (self.settings_read_at is None or not self._ready()
                or self.latest_driver_settings['instance_id'] != self.device['instance_id']):
            return None
        held = (self.control is not None and getattr(self.control, 'error', None) is None
                and self.latest_driver_settings == self.control_settings)
        if time.monotonic() - self.settings_read_at > SETTINGS_READ_MAX_AGE and not held:
            return None
        return self.latest_driver_settings

    def _ready(self):
        d = self.device or {}
        if self.require_real and (d.get('fixture') is not False
                or (d.get('led_profile') or {}).get('live_adapter') is not True):
            return False
        access = (d.get('network') or {}).get('access') or {}
        if is_real_lamp(d) and has_wireless_route_status(access) and not confirmed_control_route(access):
            return False
        return (d.get("connection", {}).get("state") == "connected"
                and d.get("enabled", True) is True
                and self._matches_route(d) and 'led.control' in available_operations(d))

    def _matches_route(self, device):
        if self.route is None:
            return True
        profile = device.get('led_profile') or {}
        access = (device.get('network') or {}).get('access') or {}
        routes = profile.get('routes', ('wireless',) if device.get('fixture') is True else ()) or ()
        return self.route in routes and access.get('current_control_path') == self.route

    def _waiting_for_route(self, device):
        if device.get('enabled') is not True:
            return False
        access = (device.get('network') or {}).get('access') or {}
        if adapter_details_pending(device):
            return self.route is None or access.get('current_control_path') == self.route
        if not is_real_lamp(device):
            return False
        if (retired_settings(device) and (device.get('led_profile') or {}).get('live_adapter') is True
                and not frame_available(device) and (self.route is None or access.get('current_control_path') == self.route)):
            return True  # A legacy settings record is readable without frame capability.
        if self.route is not None:
            return False
        if has_wireless_route_status(access):
            return not confirmed_control_route(access)
        return (access.get('current_control_path') == 'none'
                and 'led.control' not in available_operations(device))

    def _assert_real(self):
        d = self.device or {}
        if d.get('fixture') is not False:
            self._error('REAL_DEVICE_REQUIRED', '请在 EmoraOS Dev Kit Manager 选择已确认的实体 LED Module')
        if adapter_details_pending(d):
            self._error(ADAPTER_DETAILS_PENDING, ADAPTER_DETAILS_MESSAGE)
        profile = d.get('led_profile') or {}
        if profile.get('id') != 'finnox.led/1' or profile.get('live_adapter') is not True:
            self._error('LED_LIVE_ADAPTER_UNAVAILABLE',
                'Finnox 当前未提供真实灯光控制，请检查当前连接及设备能力')
        if not self._matches_route(d):
            self._error('LED_ROUTE_UNAVAILABLE', f'Finnox 当前未证明 LED Module 的 {self.route} 控制路径可用')
        if not self._ready() or not frame_available(d):
            self._error('REAL_DEVICE_UNAVAILABLE', '真实 LED Module 当前不可达、已停用或缺少灯光能力')

    @staticmethod
    def _command_record(result, body):
        command = {field: getattr(result, field) for field in
                   ('request_id', 'command_id', 'expires_at_unix_ms', 'status', 'stage',
                    'device_applied', 'fixture')}
        for field in ('route', 'original_operation', 'device_result', 'command_sequence',
                      'runtime_source_revision', 'template_host_timing', 'startup_phase', 'output_stopped',
                      'local_effect_update', 'event_id'):
            if field in body:
                command[field] = body[field]
        return command

    def _record(self, result, *, query_unknown=True):
        if result.unknown and query_unknown:
            self.last_result = result.raw
            result = invoke(result.query, timeout=4)
        response = result.raw
        self.last_result = response
        body = response.get('result') or {}
        self.last_command = self._command_record(result, body)
        invoke(result.raise_for_status)
        self.last_error = None
        led = body.get('led')
        if led is not None and self.device:
            self.device = {**self.device, 'led': copy.deepcopy(led)}
            writer = led.get('writer') or {}
            if self.control and writer:
                self.writer_id = writer.get('writer_id')
        return response

    def _drop_control(self, *, released=False):
        stack, self.control_stack = self.control_stack, None
        playback = self.browser_playback
        if playback and playback.writer == self.writer_id:
            if playback.armed:
                now = time.monotonic()
                playback.until = now + WIRELESS_RESUME_SECONDS
                playback.limit = now + WIRELESS_RESUME_LIMIT
                playback.initial_expiry_ms = time.time_ns() // 1_000_000 + WIRELESS_RESUME_SECONDS * 1000
            else:
                self.browser_playback = None
        self.browser_page = self.browser_seen = None
        self.control = None
        self.control_settings = None
        self.writer_id = None
        if stack is not None:
            if released:
                stack.pop_all()
            else:
                invoke(stack.close)

    def _passive_reply_fault(self, error):
        code = ((error.result or {}).get('error') or {}).get('code') or error.cause_code or error.code
        return ((self.device or {}).get('fixture') is False
                and code in {'RESULT_TOO_LARGE', 'OUTCOME_UNKNOWN', 'RESPONSE_TIMEOUT', 'INVALID_RESPONSE'})

    def _stop_for_passive_fault(self, error):
        self.active = False
        target = self.device or {}
        writer = ((target.get('led') or {}).get('writer') or {}).get('writer_id')
        service = self.client.summary()
        control = self.control
        if (control and writer and self.writer_id == writer and self._matches_route(target)
                and service['connected'] and service['online']):
            self.passive_stop = dict(writer_id=writer, trigger=error.public())
            try:
                self.passive_stop['response'] = self._stop_full()
            except FinnoxError as stop_error:
                self.passive_stop['error'] = stop_error.public()
            release = control.last_result
            if release and (release.raw.get('result') or {}).get('kind') == 'release':
                self.passive_stop['release'] = result_receipt(release)
        else:
            self._drop_control()
        self.last_error = error.public()

    def _maintain(self):
        # The SDK renews the device lease. The local page must still be present.
        while not self.ending.wait(.25):
            with self.lock:
                if self.client.closed:
                    return
                self._check_epoch()
                self._expire_browser()
                if self.control and self.control.error:
                    invoke_error = self.control.error
                    cause = getattr(invoke_error, '__cause__', None)
                    # The SDK ends control with CONNECTION_LOST when its MQTT link drops.
                    code, reason = ((invoke_error.code, invoke_error.reason) if invoke_error.code != 'CONNECTION_LOST'
                                    else ('LED_CONNECTION_LOST', self._connection_lost()['message']))
                    error = FinnoxError(code, reason, request_id=invoke_error.request_id,
                                        result=invoke_error.result.raw if invoke_error.result else None,
                                        cause_code=getattr(cause, 'code', None))
                    if self._passive_reply_fault(error):
                        self._stop_for_passive_fault(error)
                    else:
                        self.last_error = error.public()
                        self.active = False
                        self._drop_control()
            if self.active:
                self._poll_device()

    def browser_heartbeat(self, page, *, playing=False):
        with self.lock:
            playback = self._live_playback()
            if self.browser_page == page:
                self.browser_seen = time.monotonic()
            if playback and playback.page == page:
                now = time.monotonic()
                playback.seen = now
                if playing and (playback.until is None or playback.continuous_play(now)):
                    playback.play_seen = now
                elif not playing:
                    playback.play_seen = None

    def _live_playback(self):
        playback = self.browser_playback
        now = time.monotonic()
        limit = (playback.limit or playback.until) if playback else None
        waiting_page = (playback and playback.armed and playback.stream and not playback.recovery_phase
                        and playback.continuous_play(now))
        if playback and (now - playback.seen >= BROWSER_TIMEOUT_SECONDS
                         or limit is not None and now >= limit and not waiting_page):
            self.browser_playback = playback = None
        return playback

    @staticmethod
    def _verified_return(playback, permit, entered_ms):
        lost = unsigned(permit.get('interrupted_at_unix_ms'))
        verified = unsigned(permit.get('return_verified_at_unix_ms'))
        return (playback.armed and bool(playback.stream) and playback.continuous_play(time.monotonic())
                and 0 < lost <= playback.initial_expiry_ms and lost <= verified == entered_ms)

    @staticmethod
    def _retained_revalidation(playback, permit, now_ms):
        """Verify a timely predecessor supplied again in the current ready proof."""
        claim = permit.get('revalidation')
        if not isinstance(claim, dict):
            return False
        if any(claim.get(key) != permit.get(key) for key in
               ('recovery_id', 'previous_instance_id', 'previous_writer_id', 'instance_id')):
            return False
        staged_at = unsigned(claim.get('entered_at_unix_ms'))
        staged_end = unsigned(claim.get('expires_at_unix_ms'))
        ready_at = unsigned(permit.get('entered_at_unix_ms'))
        ready_end = unsigned(permit.get('expires_at_unix_ms'))
        if (playback.recovery_phase == 'revalidating' and staged_end != playback.recovery_expiry_ms):
            return False
        return ((0 < staged_at <= playback.initial_expiry_ms
                 or FinnoxProducer._verified_return(playback, permit, staged_at))
                and 0 < staged_end - staged_at <= RECOVERY_PHASES['revalidating'][1] * 1000
                and staged_at <= ready_at < staged_end
                and ready_at <= now_ms < ready_end
                and 0 < ready_end - ready_at <= RECOVERY_PHASES['ready_window'][1] * 1000)

    def _accept_playback_phase(self, device):
        """Bind a staged Manager deadline once on a fresh device.state read."""
        playback = self._live_playback()
        if not playback or playback.until is None:
            return
        network = device.get('network') or {}
        permit = playback_recovery(network)
        instance = device.get('instance_id')
        if playback.recovery_instance and instance != playback.recovery_instance:
            self.browser_playback = None
            return
        phase = permit.get('phase')
        recovery_id = permit.get('recovery_id')
        if (not isinstance(phase, str) or phase not in RECOVERY_PHASES
                or not isinstance(recovery_id, str) or not 0 < len(recovery_id) <= 128
                or permit.get('schema') != 'finnox.led.playback_recovery/1'
                or permit.get('cause') != playback.loss_cause
                or permit.get('service_instance') not in (None, playback.service)
                or permit.get('previous_instance_id') != playback.instance
                or permit.get('previous_writer_id') != playback.writer
                or device.get('uid') != playback.binding[0]):
            return
        if playback.recovery_id and recovery_id != playback.recovery_id:
            self.browser_playback = None
            return
        expected, duration = RECOVERY_PHASES[phase]
        expiry = unsigned(permit.get('expires_at_unix_ms'))
        now_ms = time.time_ns() // 1_000_000
        now = time.monotonic()
        remaining = (expiry - now_ms) / 1000
        if permit.get('state') != expected or remaining <= 0:
            return
        prior = permit.get('revalidation') if phase == 'ready_window' else permit
        entered = unsigned(prior.get('entered_at_unix_ms')) if isinstance(prior, dict) else 0
        verified_return = self._verified_return(playback, permit, entered) and entered <= now_ms
        late_or_unclaimed = now >= playback.until or playback.recovery_id is None
        if phase == 'ready_window':
            if (late_or_unclaimed or 'revalidation' in permit) and not self._retained_revalidation(
                    playback, permit, now_ms):
                return
        elif now >= playback.until and not (phase == 'revalidating' and verified_return
                                                  and 0 < expiry - entered <= duration * 1000):
            return
        if playback.recovery_phase == phase:
            # Repeated reads of a phase may shorten its lifetime, never renew it.
            playback.until = min(playback.until, now + remaining)
            playback.recovery_expiry_ms = min(expiry, playback.recovery_expiry_ms)
            return
        phases = tuple(RECOVERY_PHASES)
        if playback.recovery_phase and phases.index(phase) < phases.index(playback.recovery_phase):
            self.browser_playback = None
            return
        deadline = now + min(duration, remaining)
        if phase == 'waiting_for_route':
            playback.until = min(playback.until, deadline)
        else:
            if (not instance or instance == playback.instance or permit.get('instance_id') != instance
                    or permit.get('old_output_stopped') is not True
                    or playback_binding(device, playback.transport) != playback.binding
                    or not confirmed_control_route(network.get('access') or {})
                    or (device.get('led') or {}).get('writer', False) is not None):
                return
            if phase == 'ready_window' and (permit.get('safe_to_start') is not True
                                            or permit.get('service_instance') != playback.service
                                            or not active_driver_settings(device)):
                return
            if verified_return and playback.recovery_phase is None:
                # The grant stays tied to the Manager's verified return. Polling
                # preserves the page's intent but cannot refresh this deadline.
                seconds = RECOVERY_PHASES['revalidating'][1] + RECOVERY_PHASES['ready_window'][1]
                playback.limit = now + seconds - (now_ms - entered) / 1000
            playback.until = min(playback.limit, deadline)
            playback.recovery_instance = instance
        playback.recovery_phase = phase
        playback.recovery_id = recovery_id
        playback.recovery_expiry_ms = expiry

    @staticmethod
    def _resume_proof(playback, device):
        network = device.get('network') or {}
        access = network.get('access') or {}
        permit = playback_recovery(network)
        led = device.get('led') or {}
        template = led.get('template') or {}
        effective = active_driver_settings(device)
        instance = device.get('instance_id')
        staged = (playback.recovery_id is not None or 'phase' in permit or 'recovery_id' in permit)
        if staged and (not playback.recovery_id or playback.recovery_phase != 'ready_window'
                       or playback.recovery_id != permit.get('recovery_id')
                       or permit.get('phase') != 'ready_window'
                       or playback.recovery_instance != instance
                       or unsigned(permit.get('expires_at_unix_ms')) != playback.recovery_expiry_ms):
            return False
        if 'revalidation' in permit and not FinnoxProducer._retained_revalidation(
                playback, permit, time.time_ns() // 1_000_000):
            return False
        return (playback.until is not None and time.monotonic() < playback.until and bool(playback.stream)
                and access.get('current_control_path') == playback.transport and confirmed_control_route(access)
                and device.get('fixture') is False and playback_binding(device, playback.transport) == playback.binding
                and bool(instance) and instance != playback.instance and device.get('uid') == playback.binding[0]
                and led.get('writer', False) is None
                and template.get('output_mutation_blocked') is not True
                and (template.get('stop_confirmation') or {}).get('state') != 'pending'
                and effective is not None and effective['effective']['fps'] == playback.fps
                and permit.get('schema') == 'finnox.led.playback_recovery/1'
                and permit.get('state') == 'ready' and permit.get('cause') == playback.loss_cause
                and permit.get('service_instance') == playback.service
                and permit.get('previous_instance_id') == playback.instance
                and permit.get('previous_writer_id') == playback.writer
                and permit.get('instance_id') == instance
                and permit.get('old_output_stopped') is True and permit.get('safe_to_start') is True
                and unsigned(permit.get('expires_at_unix_ms')) > time.time_ns() // 1_000_000)

    def _resume_state(self, page):
        playback = self._live_playback()
        if not (playback and playback.until is not None):
            return None
        device = self.device or {}
        network = device.get('network') or {}
        access = network.get('access') or {}
        writer = ((device.get('led') or {}).get('writer') or {}).get('writer_id')
        current_binding = playback_binding(device, playback.transport)
        permit = playback_recovery(network)
        if (self.control or writer and writer != playback.writer
                or device and (device.get('uid') != playback.binding[0] or device.get('enabled') is False)
                or access.get('mode') == ('wireless' if playback.transport == 'usb' else 'wired')
                or access.get('current_control_path') in ('usb', 'wireless') and access['current_control_path'] != playback.transport
                or current_binding and current_binding != playback.binding
                or permit.get('state') == 'invalidated'):
            self.browser_playback = None
            return None
        if playback.page != page:
            return None
        return {'state': 'ready' if self._ready() and self._resume_proof(playback, device) else 'waiting',
                'token': playback.token}

    def _expire_browser(self):
        self._live_playback()
        if self.browser_page is None or time.monotonic() - self.browser_seen < BROWSER_TIMEOUT_SECONDS:
            return
        try:
            self._stop_recorded('page_timeout')
        except FinnoxError as error:
            self.last_error = error.public()

    def _ensure_control(self, admission, *, engineering_readback, authorize=None):
        if self.control and self.control_settings == admission:
            return False
        if self.control:
            self._stop_full()
        target, generation, service = self.device, self.generation, self.client.service_instance
        path = ((target.get('network') or {}).get('access') or {}).get('current_control_path')
        options = {'authorize': authorize} if authorize else {}
        context = self.client.active_control(target, admission, route=self.route or path, **options)
        expected = (admission['effective']['mode'], admission['effective']['fps'])
        stack = ExitStack()
        started_ms = time.time_ns() // 1_000_000
        try:
            control = invoke(stack.enter_context, context)
        except FinnoxError as error:
            if error.startup_writer_id or error.release_result is not None:
                self._capture_startup_cleanup(error, target, generation, service, engineering_readback)
            raise
        except BaseException:
            stack.close()
            raise
        self.control, self.control_stack = control, stack
        self.control_settings = admission
        self.control_started_ms = started_ms
        self.frame_sequence = -1
        self._record(control.last_result)
        if (control.mode, control.fps) != expected:
            self._error('LED_SETTINGS_CHANGED', '控制权与读到的驱动设置不一致')
        return True

    def _capture_startup_cleanup(self, error, target, generation, service, engineering_readback):
        path = ((target.get('network') or {}).get('access') or {}).get('current_control_path')
        record = dict(writer_id=error.startup_writer_id, uid=target['uid'], instance_id=target['instance_id'],
                         service_instance=service, route=path, start_status=error.startup_status)
        boots = set()
        known = (target.get('driver_identity') or {}).get('boot')
        if known:
            boots.add(str(known))
        for response in (error.result, (error.release_result or {}).get('response')):
            body = (response or {}).get('result') or {}
            route = body.get('route') or {}
            if route:
                if (route.get('uid'), route.get('kind'), body.get('instance_id')) != (target['uid'], path, target['instance_id']):
                    record['identity_mismatch'] = True
                if route.get('boot'):
                    boots.add(str(route['boot']))
        boot = next(iter(boots)) if len(boots) == 1 else ''
        if (not record.get('identity_mismatch') and 0 < len(boot) <= 10
                and boot.isascii() and boot.isdecimal() and int(boot)):
            record['boot'] = boot
        if engineering_readback and target.get('fixture') is False:
            self._read_release_state(target, record, generation)
        error.startup_cleanup = record
        start = (error.result or {}).get('result') or {}
        self.last_release = {**record, 'release': error.release_result,
                             'start_receipt': dict(original_operation=start.get('original_operation'),
                                                   command_id=start.get('command_id'), request_id=error.request_id)}

    def _observe_route_shutdown(self, target, led, *, previous=None, source='catalog'):
        proof = shutdown_projection(target, led)
        if proof is not None:
            self._remember_route_shutdown(target, proof, source, previous=previous)

    def _remember_route_shutdown(self, target, proof, source, *, previous=None):
        loss = unsigned(proof['route_lost_at_unix_ms'])
        if self.control_started_ms and loss < self.control_started_ms:
            return
        old = self.route_shutdown or {}
        service = self.client.service_instance
        same_lamp = old.get('service_instance') == service and old.get('uid') == target['uid']
        same_loss = same_lamp and unsigned(old['route_lost_at_unix_ms']) == loss
        if same_lamp and old.get('source') != 'release_rejection' and unsigned(old['route_lost_at_unix_ms']) > loss:
            return
        prior = (((previous or target).get('network') or {}).get('wireless_route') or {})
        if (not wireless_binding(prior) or prior.get('uid') != target['uid']
                or unsigned(prior.get('target_boot')) != unsigned(proof['target_boot'])):
            prior = old.get('wireless_route') if same_lamp and old.get('target_boot') == proof['target_boot'] else None
        self.route_shutdown = {**proof, 'source':source, 'uid':target['uid'], 'device_id':target['id'],
                               'instance_id':old['instance_id'] if same_loss else target['instance_id'],
                               'service_instance':service, 'generation':self.generation,
                               'writer_id':old.get('writer_id') if same_loss else self.writer_id,
                               'wireless_route':copy.deepcopy(prior)}
        if same_loss and old.get('readback') and old['generation'] == self.generation:
            self.route_shutdown['readback'] = old['readback']
            self.route_shutdown['writer_readback'] = old.get('writer_readback')
            if (old['readback']['instance_id'] == target['instance_id']
                    and unsigned(old['power_observed_at_unix_ms']) > unsigned(proof.get('power_observed_at_unix_ms'))):
                self.route_shutdown.update(current_power_on=old['current_power_on'],
                                           last_observed_power_on=old['last_observed_power_on'],
                                           power_observed_at_unix_ms=old['power_observed_at_unix_ms'])
        self.active = False
        # HOST has retired the route and its lease. Discard the local writer.
        self._drop_control(released=True)

    def _route_shutdown_view(self, service):
        if self.route_shutdown is None:
            return None
        record = self.route_shutdown.copy()
        current_service = (record['service_instance'] == self.client.service_instance
                           and service['connected'] and service['online'])
        if not current_service or record['generation'] != self.generation:
            record.update(current_power_on=None, readback=None, writer_readback=None)
        record['readback_available'] = bool(current_service and not self.active and not self.control
            and record.get('wireless_route') and callable(getattr(self.client, 'read_wireless_release_state', None)))
        return record

    def snapshot(self, *, poll=True, browser_page=None):
        """Return a detached state dictionary for the selected LED Module and writer."""
        if poll:
            self._poll_device()
        with self.lock:
            service = self._check_epoch()
            device = self.device.copy() if self.device else None
            observe_output = getattr(self.client, 'observed_native_output', None)
            if device and callable(observe_output) and service['connected'] and service['online']:
                led = observe_output(device)
                if led:
                    self._observe_route_shutdown(device, led, source='mqtt')
                    if self.active:
                        device['led'] = with_frame_observation(device.get('led') or {}, led)
            driver_settings = self._driver_settings()
            active_control_api = getattr(self.client, 'active_control_api', False)
            support = dict(canvas=bool(driver_settings and active_control_api and frame_available(device or {})))
            frames_only = retired_settings(device or {})
            # The legacy light event supplies compatibility state. Native
            # template and frame state comes from the catalog and receipt.
            observe_light = device and (device.get("fixture") is True or "light" in device)
            observed = self.client.observed(device["id"]) if observe_light else None
            if observed and observed.get("instance_id") == device["instance_id"]:
                incoming, current = observed.get("light", {}), device.get("light", {})
                # A retained/late MQTT observation must not replace a newer
                # device.state result. Validity uses the original source time.
                if (incoming.get("revision", -1), int(incoming.get("observed_at_unix_ms", 0))) >= (
                        current.get("revision", -1), int(current.get("observed_at_unix_ms", 0))):
                    device["light"] = incoming
            if device and device.get("light"):
                light = device["light"] = device["light"].copy()
                age = int(time.time() * 1000) - int(light.get("observed_at_unix_ms", 0))
                light["valid"] = (light.get("valid") is True and self._ready()
                                  and 0 <= age <= light.get("max_age_ms", 0))
            settings_status = (device or {}).get('led_settings')
            settings_state = None
            if (service["connected"] and service["online"] and self._ready()
                    and isinstance(settings_status, dict)
                    and settings_status.get('schema') == LED_SETTINGS_SCHEMA
                    and settings_status.get('instance_id') == device['instance_id']):
                settings_state = settings_status.get('state')
            claimed = bool(self.control and self.writer_id and
                           ((device or {}).get('led', {}).get('writer') or {}).get('writer_id') == self.writer_id)
            devices = [browser_device(d) for d in self.devices]
            if device:
                device = browser_device(device)
            return copy.deepcopy(dict(
                schema="finnox.led.producer/1", snapshot_revision=str(time.monotonic_ns()),
                service=service, devices=devices, selected=device, driver_settings=driver_settings,
                adapter_details_pending=adapter_details_pending(device or {}),
                driver_settings_state=settings_state,
                frame_settings_required=frames_only,
                reattaching_uid=self.selected_identity[0] if self.reattaching and self.selected_identity else None,
                active_control_api=active_control_api,
                ready=bool(service["connected"] and service["online"] and self._ready()),
                active=bool(self.active and driver_settings), settings=self.settings,
                writer_id=self.writer_id, claimed=claimed,
                browser_page=self.browser_page, browser_exit=self.browser_exit,
                browser_resume=self._resume_state(browser_page),
                sent=self.sent, skipped=self.skipped, last_result=self.last_result, last_command=self.last_command,
                error=self.last_error, require_real=self.require_real, route=self.route,
                sdk_version=self.client.sdk_version,
                passive_stop=self.passive_stop, last_release=self.last_release,
                route_shutdown=self._route_shutdown_view(service),
                features=support, protocol="finnox.device.request/1",
                missing="" if support['canvas'] else "当前设备尚未开放实时画板输出"))

    def _target(self, instance_id, *, releasing=False, read_only=False):
        service = self._check_epoch()
        if not service['connected'] or not service['online']:
            self._error('FINNOX_OFFLINE', 'Finnox 服务当前离线')
        if not self.device:
            self._error("NO_DEVICE", "请先在 Finnox 目录中选择 LED Module")
        if instance_id != self.device["instance_id"]:
            self._error("STALE_DEVICE", "网页设备实例已过期，请刷新后重新开始")
        if releasing and self.control:
            return self.device  # Release remains bound to the existing SDK lease.
        if read_only:
            return self.device
        if self.require_real:
            self._assert_real()
        if not self._ready():
            self._error("DEVICE_UNAVAILABLE", "Finnox 中的 LED Module 当前不可达或已停用")
        return self.device

    def _require_admission(self, *, revision=None, active=False):
        admission = self._driver_settings()
        if not admission or (active and self.control_settings != admission):
            self._error('LED_SETTINGS_NOT_ACTIVE', '等待 EmoraOS Dev Kit Manager 确认当前全画面设置')
        if revision is not None and revision != admission['revision']:
            self._error('LED_SETTINGS_CHANGED', '页面的驱动设置已过期，请检查当前设置后重新开始')
        return admission

    def start(self, settings, instance_id, *, settings_revision, engineering_readback=False,
              browser_page=None, resume=False, stress_grant=None, stress_writer_id=None):
        """Acquire the current device writer and start output.

        Args:
            settings: Frame brightness as an integer from 0 to 255.
            instance_id: Current selected instance ID from snapshot().
            settings_revision: Current driver-settings revision string.
            engineering_readback: Request additional device readback where available.
            browser_page: Optional page identity for browser lease cleanup.
            stress_grant, stress_writer_id: Retired product arguments.

        Returns:
            Updated snapshot, including the active stream or writer identity.

        Raises:
            FinnoxError: The device, revision, capability or writer is unavailable.
        """
        if stress_grant is not None or stress_writer_id is not None:
            self._error(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE)
        self._validate_settings(settings)
        with self.lock:
            target = self._target(instance_id, read_only=True)
            if self.active:
                self._error('OUTPUT_ACTIVE', 'LED Module 已经输出，请使用当前控制权更新内容')
            playback = None
            if resume:
                if not browser_page or (self._resume_state(browser_page) or {}).get('state') != 'ready':
                    self._error('LED_RESUME_UNAVAILABLE', '连接或播放条件已改变，请重新开始输出')
                playback = self.browser_playback
            self.browser_playback = None
            # Read the same device.state again at the write boundary. The SDK
            # checks the expected revision through acquire/configure as well.
            try:
                observed = self.client.refresh_device(target)
            except FinnoxError:
                self.settings_read_at = None
                self.active = False
                self._drop_control()
                raise
            service = self._check_epoch()
            if self.device is not target:
                self._error('STALE_DEVICE', '读回期间 Finnox 服务或 LED Module 已改变')
            self._accept_device_read(observed, service)
            if retired_settings(observed):
                self._error(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE)
            target = self._target(instance_id)
            def authorize(current):
                if (time.monotonic() >= playback.until
                        or time.monotonic() - playback.seen >= BROWSER_TIMEOUT_SECONDS
                        or not self._resume_proof(playback, current)):
                    self._error('LED_RESUME_UNAVAILABLE', '连接或播放条件已改变，请重新开始输出')
            if playback:
                authorize(observed)
            result = self._start_frames(settings, target, settings_revision, engineering_readback,
                                        authorize=authorize if playback else None)
            if playback:
                stream = ((self.device or {}).get('led') or {}).get('stream_id')
                if not stream or stream == playback.stream or self.writer_id == playback.writer:
                    self._stop_full()
                    self._error('LED_RESUME_UNAVAILABLE', '未确认新的控制权和画面流，请重新开始输出')
            self.reattaching = False
            result['reattaching_uid'] = None
            if browser_page and self.control:
                self.browser_page, self.browser_seen = browser_page, time.monotonic()
                self.browser_exit = None
                result.update(browser_page=browser_page, browser_exit=None)
                network = target.get('network') or {}
                transport = (network.get('access') or {}).get('current_control_path')
                binding = playback_binding(target, transport)
                if (binding and self.writer_id and target.get('fixture') is False
                        and confirmed_control_route(network.get('access') or {})
                        and transport in ('wireless', 'usb')):
                    self.browser_playback = BrowserPlayback(browser_page, service['service_instance'],
                        instance_id, self.writer_id, playback.token if playback else self.writer_id,
                        binding, self.control.fps, self.browser_seen, transport=transport)
            return result

    def _start_frames(self, settings, target, revision, engineering_readback=False, *, authorize=None):
        admission = self._settings_revision(revision)
        if not frame_available(target):
            self._error('LED_FRAME_UNAVAILABLE', '当前设备未开放实时画板输出')
        self.passive_stop = self.last_release = self.route_shutdown = None
        try:
            acquired = self._ensure_control(admission, engineering_readback=engineering_readback, authorize=authorize)
            if acquired and target.get('fixture') is False:
                self._accept_device_read(self.client.refresh_device(self.device), self._check_epoch())
                self._target(target['instance_id'])
                self._require_admission(revision=admission['revision'], active=True)
                writer_id = ((self.device.get('led') or {}).get('writer') or {}).get('writer_id')
                if not writer_id:
                    self._error('NO_WRITER', '设备未读回刚申请的控制权')
                self.writer_id = writer_id
                self.last_poll = time.monotonic()
        except FinnoxError as error:
            self.active = False
            self.last_command = None
            self.last_error = error.public()
            if error.result is not None:
                self.last_result = copy.deepcopy(error.result)
            self._drop_control()
            raise
        self.settings = settings.copy()
        self.active = True
        return self.snapshot(poll=False)

    def _settings_revision(self, revision, *, active=False):
        if not isinstance(revision, str) or not unsigned(revision):
            self._error('LED_SETTINGS_REVISION_REQUIRED', '输出需要当前驱动设置修订号')
        return self._require_admission(revision=revision, active=active)

    def _validate_settings(self, settings):
        if (settings.get('mode', 'frame') != 'frame'
                or settings.keys() & {'effect', 'color', 'color2', 'period_ms', 'transition_ms',
                                      'direction', 'form', 'keep_phase', 'palette', 'pulse'}):
            self._error(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE)
        if set(settings) - {'brightness'}:
            self._error('LED_SETTINGS_READ_ONLY', 'LED Studio 只接收画面亮度。输出设置请在 EmoraOS Dev Kit Manager 调整')
        brightness = settings.get('brightness')
        if type(brightness) is not int or not 0 <= brightness <= 255:
            self._error('INVALID_ARGUMENT', '亮度必须为 0–255 整数')

    def update(self, settings, instance_id, *, settings_revision, expected_writer_id=None,
               template_stress=False):
        """Update brightness for subsequent frames from the current writer."""
        if template_stress:
            self._error(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE)
        self._validate_settings(settings)
        with self.lock:
            target = self._target(instance_id)
            writer = ((target.get('led') or {}).get('writer') or {}).get('writer_id')
            if not (self.active and self.control and expected_writer_id == self.writer_id == writer and writer):
                self._error('NO_WRITER', '原灯光控制权已结束，本次更新未下发')
            self._settings_revision(settings_revision, active=True)
            self.settings = settings.copy()
            return self.snapshot(poll=False)

    def submit_template(self, *args, **kwargs):
        self._error(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE)

    def frame(self, body):
        """Queue a frame on the current frame stream and return its receipt.

        Args:
            body: Dictionary with instance_id, stream_id, an increasing
                sequence, created_at_unix_ms in Unix milliseconds, and rgb
                containing 192 integers from 0 to 255 in raw MQTT RGB triplet order.
                Apply any frame brightness scaling before passing rgb.

        Raises:
            FinnoxError: The writer, input frame or active mode is invalid.
        """
        with self.lock:
            service = self._check_epoch()
            if self.control is not None and service['connected'] and not service['online']:
                # Short same-instance offline: hold frames, keep the writer (R7).
                self.skipped += 1
                return {'accepted': False, 'reason': 'SERVICE_OFFLINE', 'sent': self.sent, 'skipped': self.skipped}
            target = self._target(body.get('instance_id'))
            self._require_admission(active=True)
            if not frame_available(target):
                self._error('LED_FRAME_UNAVAILABLE', '当前设备未开放实时画板输出')
            if not (self.active and self.control):
                self._error('NO_WRITER', '画板尚未取得 Finnox 输出控制权')
            if body.get('stream_id') != self.device['led']['stream_id']:
                self.skipped += 1
                return {'accepted': False, 'reason': 'STALE_FRAME_STREAM'}
            rgb = body.get('rgb')
            _validate_frame(rgb)
            try:
                sequence, created = int(body['sequence']), int(body['created_at_unix_ms'])
            except (KeyError, ValueError, TypeError):
                self._error('INVALID_FRAME', '画面序号和原生成时刻无效')
            if not 0 <= sequence <= 0xffffffffffffffff or sequence <= self.frame_sequence:
                self._error('STALE_FRAME', '网页画面序号必须递增')
            self.frame_sequence = sequence  # Browser input ordering, not MQTT frame numbering.
            receipt = invoke(self.control.frame, bytes(rgb), created_at_unix_ms=created, ttl_ms=200)
            if receipt.queued:
                self.sent += 1
                if self.browser_playback:
                    self.browser_playback.armed = True
                    self.browser_playback.stream = body['stream_id']
            else:
                self.skipped += 1
            return dict(accepted=receipt.queued, completion_scope=receipt.completion_scope,
                        sequence=str(receipt.sequence), input_sequence=str(sequence),
                        reason='FRAME_EXPIRED' if receipt.reason == 'FRAME_EXPIRED_OR_FUTURE' else receipt.reason,
                        sent=self.sent, skipped=self.skipped)

    def pulse(self, *args, **kwargs):
        self._error(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE)

    def _stop_full(self, *, engineering_readback=False):
        self.browser_playback = None
        self.active = False
        control = self.control
        if self.device.get('fixture') is False and callable(getattr(control, 'release', None)):
            return self._release_control(control, engineering_readback)
        try:
            return self._record(invoke(control.set_on, False))
        finally:
            self._drop_control()

    def _stop_recorded(self, cause, *, engineering_readback=False):
        self.browser_playback = None
        started = time.monotonic()
        access = (self.device.get('network') or {}).get('access') or {}
        record = dict(cause=cause, writer_id=self.writer_id, instance_id=self.device['instance_id'],
                      page_id=self.browser_page, uid=self.device['uid'], route=access.get('current_control_path'),
                      service_instance=self.client.service_instance,
                      last_page_seen_ms=round((started - self.browser_seen) * 1000))
        try:
            return self._stop_full(engineering_readback=engineering_readback)
        except FinnoxError as error:
            record['error'] = error.code
            raise
        finally:
            release = self.last_release or {}
            if release.get('writer_id') == record['writer_id'] and release.get('instance_id') == record['instance_id']:
                receipt = release.get('release') or {}
                result = (receipt.get('response') or {}).get('result') or {}
                record.update(status=receipt.get('status'), original_operation=result.get('original_operation'),
                              output_stopped=result.get('output_stopped'))
            record.update(elapsed_ms=round((time.monotonic() - started) * 1000), local_writer_retired=not self.control)
            self.browser_exit = record
            print("Studio browser exit " + json.dumps(record, ensure_ascii=False), file=sys.stderr, flush=True)

    def _release_control(self, control, engineering_readback):
        target = self.device
        record = dict(writer_id=self.writer_id, instance_id=target['instance_id'],
                      service_instance=self.client.service_instance, uid=target['uid'],
                      route=((target.get('network') or {}).get('access') or {}).get('current_control_path'))
        previous_result, generation = control.last_result, self.generation
        not_sent = False
        try:
            result = invoke(control.release)
            if result is None:
                self._error('RELEASE_UNCONFIRMED', '原租约释放未返回结果')
            record['release'] = result_receipt(result)
            return self._record(result, query_unknown=False)
        except FinnoxError as error:
            record['error'] = self.last_error = error.public()
            if error.result is not None:
                self.last_result = copy.deepcopy(error.result)
            result = control.last_result
            if (result is not None and result is not previous_result
                    and result.request_id and result.request_id == error.request_id):
                record['release'] = result_receipt(result)
            not_sent = record['route'] == 'wireless' and retired_route_rejection(error)
            if not_sent:
                led = target.get('led') or {}
                native = led.get('native') or {}
                prior = ((target.get('network') or {}).get('wireless_route') or {})
                boot = (target.get('driver_identity') or {}).get('boot') or prior.get('target_boot')
                matches = unsigned(boot) != 0 and unsigned((native.get('device_time') or {}).get('boot')) == unsigned(boot)
                last_power = (native.get('status_facts') or {}).get('powered') if matches else None
                reply = ((error.result or {}).get('result') or {})
                self._remember_route_shutdown(target, dict(status='NOT_SENT', reason='LED_ROUTE_CHANGED',
                    route_lost_at_unix_ms=str(time.time_ns() // 1_000_000), target_boot=boot,
                    command_id=reply.get('command_id'), original_operation=None, current_power_on=None,
                    last_observed_power_on=last_power,
                    power_observed_at_unix_ms=native.get('status_observed_at_unix_ms') if type(last_power) is bool else None),
                    'release_rejection')
            raise
        finally:
            # SDK release retires the local lease even if its result is unknown.
            self._drop_control(released=True)
            self.last_release = record
            if engineering_readback and not not_sent:
                self._read_release_state(target, record, generation)

    def read_shutdown(self, instance_id):
        with self.lock:
            service = self._check_epoch()
            record = self._route_shutdown_view(service)
            if not record or record['instance_id'] != instance_id or not record['readback_available']:
                self._error('SHUTDOWN_READBACK_UNAVAILABLE', '当前没有可从原 2.4G 接收机 核验的关断记录')
            generation = self.generation
        current, evidence = self.client.read_wireless_release_state(
            record['wireless_route'], service=record['service_instance'], generation=generation,
            timeout=RELEASE_READBACK_SECONDS, reselect_receiver=True)
        facts = evidence['status']
        powered = (facts.get('status_facts') or {}).get('powered')
        observed = unsigned(facts.get('status_observed_at_unix_ms'))
        if (current.get('id') != record['device_id'] or type(powered) is not bool
                or observed <= unsigned(record['route_lost_at_unix_ms'])):
            self._error('SHUTDOWN_READBACK_UNPROVEN', '状态样本缺少本次掉线之后的同板供电证据')
        with self.lock:
            self._check_epoch()
            current_record = self.route_shutdown or {}
            if (generation != self.generation or self.active or self.control
                    or self.client.service_instance != record['service_instance']
                    or any(current_record.get(key) != record[key]
                           for key in ('uid', 'instance_id', 'route_lost_at_unix_ms', 'target_boot'))):
                self._error('STALE_DEVICE', '状态读取期间目标或输出控制权已改变')
            current_record.update(current_power_on=powered, readback=evidence,
                                  last_observed_power_on=powered, power_observed_at_unix_ms=str(observed),
                                  generation=generation)
            led = current.get('led') or {}
            writer = led.get('writer')
            if 'writer' in led and (writer is None or (isinstance(writer, dict) and writer.get('writer_id'))):
                current_record['writer_readback'] = dict(writer_id=writer['writer_id'] if writer else None)
            self.device = current
            self.devices = [current if item['id'] == current['id'] else item for item in self.devices]
            self.last_poll = time.monotonic()
            return self.snapshot(poll=False)

    def _read_release_state(self, target, record, generation):
        record['power_off_confirmed'] = False
        self._check_epoch()
        if generation != self.generation or self.client.service_instance != record['service_instance']:
            record['readback_error'] = dict(code='STALE_SERVICE', message='关断后 Finnox 连接或实例已改变')
            return
        network = target.get('network') or {}
        path = record['route']
        prior = network.get('wireless_route') or {}
        pinned = path == 'wireless' and wireless_binding(prior) and prior['uid'] == target['uid'] and prior.get('rf_peer_epoch')
        if pinned:
            record['wireless_route'] = copy.deepcopy(prior)
        body = ((record.get('release') or {}).get('response') or {}).get('result') or {}
        result_route, original = body.get('route') or {}, body.get('original_operation') or {}
        returned = (result_route.get('boot') if body.get('instance_id') == record['instance_id']
                    and result_route.get('kind') == path and result_route.get('uid') == target['uid']
                    and result_route.get('boot') == original.get('boot') else None)
        boots = {str(boot) for boot in (record.get('boot'), (target.get('driver_identity') or {}).get('boot'),
                                       prior.get('target_boot') if pinned else None, returned) if boot}
        if len(boots) > 1 or record.get('identity_mismatch'):
            record['readback_error'] = dict(code='STALE_DEVICE', message='原关断的 LED Module 标识或启动代不一致')
            return
        if boots:
            record['boot'] = boots.pop()
        until = time.monotonic() + RELEASE_READBACK_SECONDS
        current = None
        try:
            evidence = self._read_evidence(status_only=True, instance_id=record['instance_id'])
            if (evidence['service_instance'] != record['service_instance']
                    or evidence['uid'] != target['uid'] or evidence['route'] != path):
                self._error('STALE_DEVICE', '状态读取与原 LED Module 或路径不符')
            record['readback'] = evidence
            record['readback_path'] = 'original_instance'
        except FinnoxError as error:
            record['readback_error'] = error.public()
        recover = getattr(self.client, 'read_wireless_release_state', None)
        if pinned and callable(recover) and 'readback_error' in record and retired_wireless_read(record['readback_error'], prior):
            try:
                current, record['readback'] = recover(prior, service=record['service_instance'], generation=generation,
                                                     timeout=max(0, until - time.monotonic()))
                record['readback_path'] = 'verified_wireless_route'
            except FinnoxError as error:
                record['route_recheck_error'] = error.public()
        else:
            try:
                current = self.client.refresh_device(target, timeout=max(.001, until - time.monotonic()))
            except FinnoxError as error:
                record['writer_readback_error'] = error.public()

        evidence = record.get('readback') or {}
        status = evidence.get('status') or {}
        stamp = status.get('device_time') or {}
        record['power_off_confirmed'] = (
            evidence.get('status_valid') is True and evidence.get('route') == path
            and status.get('state') == 'idle' and (status.get('status_facts') or {}).get('powered') is False
            and stamp.get('clock_domain') == 'device_boot_ms' and bool(record.get('boot'))
            and str(stamp.get('boot')) == record['boot'])
        if current is None:
            return
        try:
            self._check_epoch()
            instance = evidence.get('instance_id', record['instance_id'])
            if (generation != self.generation or self.client.service_instance != record['service_instance']
                    or current.get('instance_id') != instance or current.get('id') != target['id']
                    or current.get('uid') != target['uid'] or not self._matches_route(current)):
                self._error('STALE_DEVICE', '控制权读取期间 LED Module 实例或路径已改变')
            self.device = current
            self.devices = [current if item['id'] == current['id'] else item for item in self.devices]
            led = current.get('led') or {}
            writer = led.get('writer')
            if 'writer' in led and (writer is None or (isinstance(writer, dict) and writer.get('writer_id'))):
                record['writer_readback'] = dict(writer_id=writer['writer_id'] if writer else None)
            self.last_poll = time.monotonic()
        except FinnoxError as error:
            record['writer_readback_error'] = error.public()

    def evidence(self, *, status_only=False, periodic_frame=False):
        """Read current device facts through the registered SDK operations."""
        if not self.require_real:
            self._error('REAL_DEVICE_REQUIRED', '采样需要以 --require-real 启动 LED Studio')
        return self._read_evidence(status_only=status_only, periodic_frame=periodic_frame)

    def _check_status_retry_writer(self, target, trace, generation, writer, stream, route):
        led = target.get('led') or {}
        lease = led.get('writer') or {}
        settings = self._driver_settings()
        if (not self.active or not self.control or self.generation != generation or self.writer_id != writer
                or self.client.service_instance != trace['service_instance'] or not settings or settings != self.control_settings
                or target.get('uid') != trace['uid'] or target.get('instance_id') != trace['instance_id']
                or target.get('connection', {}).get('state') != 'connected' or not self._matches_route(target)
                or led.get('stream_id') != stream or lease.get('writer_id') != writer
                or not unsigned(lease.get('remaining_ms'))):
            self._error('STALE_STATUS_SAMPLE', '状态重读期间画面流、控制权或设备实例已失效')
        if route['kind'] == 'wireless':
            wireless = (target.get('network') or {}).get('wireless_route') or {}
            if (wireless.get('target_boot') != route['boot']
                    or wireless.get('rf_peer_epoch') != route['owner_generation']
                    or wireless.get('start_generation') != route.get('start_generation')
                    or wireless.get('connection_generation') != route.get('connection_generation')):
                self._error('STALE_STATUS_SAMPLE', '状态重读期间无线启动代或连接代已改变')

    def _retry_periodic_status(self, handle, target, generation, writer, trace, first, deadline, route, stream):
        body = (first.result or {}).get('result') or {}
        device = body.get('device_result') or {}
        operation = body.get('original_operation') or {}
        refusal = body.get('status_read') or {}
        if (body.get('kind') != 'status' or body.get('status') != 'NOT_EXECUTED'
                or body.get('device_accepted') is not False or body.get('device_applied') is not False
                or body.get('instance_id') != target['instance_id'] or body.get('route') != route
                or device.get('code') != 1 or device.get('stage') != 'none'
                or refusal.get('state') != 'busy' or refusal.get('first_refusal') is not None
                or operation.get('opcode') != 130 or not unsigned(operation.get('operation'))
                or operation.get('boot') != route.get('boot')
                or operation.get('owner_generation') != route.get('owner_generation')):
            raise first
        attempts = trace['status_read_attempts'] = [first.public()]
        expires = unsigned(body.get('expires_at_unix_ms'))
        received = unsigned(body.get('received_at_unix_ms'))
        raw_hint = device.get('retry_after_us')
        hint = unsigned(raw_hint)
        if not received or expires <= received or str(hint) != str(raw_hint):
            raise first
        deadline = min(deadline, time.monotonic() + (expires - time.time_ns() // 1_000_000) / 1000)
        delay = max(STATUS_RETRY_MIN_DELAY, hint / 1e6)
        if time.monotonic() + delay >= deadline:
            raise first
        time.sleep(delay)
        with self.lock:
            current = self._target(target['instance_id'])
            self._check_status_retry_writer(current, trace, generation, writer, stream, route)
        left = deadline - time.monotonic()
        if left <= 0:
            raise first
        try:
            status = invoke(handle.read_status, timeout=left)
        except FinnoxError as error:
            attempts.append(error.public())
            raise
        attempts.append(status.result.raw)
        reply = status.result.raw.get('result') or {}
        retry_op = reply.get('original_operation') or {}
        sample = reply.get('sample') or {}
        stamp = sample.get('device_time') or {}
        submitted = unsigned(reply.get('submitted_at_unix_ms'))
        observed = unsigned(sample.get('status_observed_at_unix_ms'))
        returned = unsigned(reply.get('received_at_unix_ms'))
        if (not status.valid or reply.get('kind') != 'status' or reply.get('status') != 'COMPLETED'
                or reply.get('device_accepted') is not True or (reply.get('status_read') or {}).get('state') != 'confirmed'
                or reply.get('instance_id') != target['instance_id'] or reply.get('route') != route
                or retry_op.get('opcode') != 130 or not unsigned(retry_op.get('operation'))
                or retry_op.get('boot') != route.get('boot')
                or retry_op.get('owner_generation') != route.get('owner_generation')
                or retry_op['operation'] == operation['operation']
                or stamp.get('boot') != route.get('boot')
                or not received < submitted <= observed <= returned <= expires):
            self._error('STALE_STATUS_SAMPLE', '状态重读缺少同一设备及路由的新鲜回执')
        return status, deadline

    @staticmethod
    def _busy_output_read(error, target, status):
        record = (error.result or {}).get('result') or {}
        device = record.get('device_result') or {}
        route = record.get('route') or {}
        op = record.get('original_operation') or {}
        boot = (status.raw.get('device_time') or {}).get('boot')
        path = ((target.get('network') or {}).get('access') or {}).get('current_control_path')
        return (status.valid and boot and record.get('kind') == 'output'
                and record.get('status') == 'NOT_EXECUTED' and record.get('device_accepted') is False
                and record.get('device_applied') is False and device.get('code') == 1 and device.get('stage') == 'none'
                and record.get('instance_id') == target['instance_id'] and route.get('uid') == target['uid']
                and route.get('kind') == path and route.get('boot') == boot and op.get('boot') == boot
                and route.get('owner_generation') and route['owner_generation'] == op.get('owner_generation')
                and op.get('opcode') == 130 and op.get('operation'))

    def _read_output_sample(self, handle, target, status, generation, writer, attempts):
        deadline = time.monotonic() + 3
        try:
            return invoke(handle.read_output, timeout=3, counters=True)
        except FinnoxError as first:
            if not self._busy_output_read(first, target, status):
                raise
            attempts.append(first.public())
            record = first.result['result']
            route = record['route']
            expires = str(record.get('expires_at_unix_ms', ''))
            if not expires.isascii() or not expires.isdecimal() or len(expires) > 16:
                return None
            deadline = min(deadline, time.monotonic() + (int(expires) - time.time_ns() // 1_000_000) / 1000)
            hint = str(first.result['result']['device_result'].get('retry_after_us', '0'))
            if not hint.isascii() or not hint.isdecimal() or len(hint) > 10:
                return None
            backoff = max(.04, int(hint) / 1e6)
            if time.monotonic() + backoff >= deadline:
                return None
        time.sleep(backoff)
        with self.lock:
            current = self._target(target['instance_id'])
            if (self.generation != generation or self.writer_id != writer or
                    (current.get('network') or {}).get('access') != (target.get('network') or {}).get('access')):
                self._error('STALE_OUTPUT_SAMPLE', '输出重采之前实例、路由或控制权已变化')
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        try:
            reading = invoke(handle.read_output, timeout=left, counters=True)
        except FinnoxError as second:
            if not self._busy_output_read(second, target, status) or second.result['result']['route'] != route:
                raise
            attempts.append(second.public())
            return None
        accepted = reading.result.raw
        attempts.append(accepted)
        if (accepted.get('result') or {}).get('route') != route:
            self._error('STALE_OUTPUT_SAMPLE', '输出重采返回了不同路由或代次')
        return reading

    def _read_evidence(self, *, status_only, instance_id=None, periodic_frame=False):
        with self.lock:
            target = self._target(instance_id or (self.device or {}).get('instance_id'))
            instance, generation = target['instance_id'], self.generation
            handle = self.client.led(target)
            writer = self.writer_id
            stream = (target.get('led') or {}).get('stream_id')
            route = (self.last_command or {}).get('route') or {}
            path = ((target.get('network') or {}).get('access') or {}).get('current_control_path')
            retry_status = (periodic_frame and self.active and writer and stream and route.get('uid') == target['uid']
                            and route.get('kind') == path and route.get('boot') and route.get('owner_generation'))
            trace = dict(uid=target['uid'], instance_id=instance, service_instance=self.client.service_instance,
                         status_reads=[], output_read_attempts=[])
        try:
            return self._collect_evidence(handle, target, generation, writer, status_only, trace,
                                          retry=(route, stream) if retry_status else None)
        except FinnoxError as error:
            error.readback = trace
            raise

    def _collect_evidence(self, handle, target, generation, writer, status_only, trace, *, retry=None):
        instance = target['instance_id']

        def read_status(retry=None):
            deadline = time.monotonic() + STATUS_READ_SECONDS
            try:
                result = invoke(handle.read_status, timeout=STATUS_READ_SECONDS)
            except FinnoxError as error:
                if retry is None:
                    raise
                result, deadline = self._retry_periodic_status(handle, target, generation, writer,
                                                              trace, error, deadline, *retry)
                left = deadline - time.monotonic()
                if left <= 0:
                    raise
                observed = self.client.refresh_device(target, timeout=left)
                with self.lock:
                    current = self._target(instance)
                    for device in (current, observed):
                        self._check_status_retry_writer(device, trace, generation, writer, retry[1], retry[0])
                if time.monotonic() >= deadline:
                    raise
            trace['status_reads'].append(dict(status_valid=result.valid, status=result.raw,
                                              receipt=result.result.raw))
            return result

        status = read_status(retry)
        output = output_error = None
        attempts = trace['output_read_attempts']
        if not status_only:
            try:
                try:
                    output = self._read_output_sample(handle, target, status, generation, writer, attempts)
                    if output is None and attempts:
                        output_error = attempts[-1]
                except FinnoxError as error:
                    if error.code not in {'INVALID_LED_ARGUMENTS', 'LED_OPERATION_UNAVAILABLE', 'FAILED'}:
                        raise
                    output_error = error.public()
                    output = invoke(handle.read_output, timeout=2)
            except FinnoxError as error:
                result = (error.result or {}).get('result') or {}
                route = result.get('route') or {}
                operation = result.get('original_operation') or {}
                boot = (status.raw.get('device_time') or {}).get('boot')
                current_path = ((target.get('network') or {}).get('access') or {}).get('current_control_path')
                if (not status.valid or not boot or result.get('kind') != 'output'
                        or result.get('status') != 'OUTCOME_UNKNOWN' or not operation.get('operation')
                        or result.get('instance_id') != instance or route.get('uid') != target['uid']
                        or route.get('kind') != current_path or route.get('boot') != boot
                        or operation.get('boot') != boot):
                    raise
                # The optional output query supplied an original outcome.
                # A fresh status read must still prove the safety boundary.
                output_error = error.public()
                trace['prior_output_error'] = output_error
                status = read_status()
        trace['output_response'] = output.result.raw if output else None
        observed = handle.info.raw
        route = ((observed.get('network') or {}).get('access') or {}).get('current_control_path')
        trace['observed_identity'] = dict(uid=observed.get('uid'), instance_id=observed.get('instance_id'), route=route)
        link = link_error = None
        if not status_only:
            try:
                link = self._link_telemetry(handle, observed, route)
            except FinnoxError as error:
                link_error = error.public()
        with self.lock:
            current = self._target(instance)
            if (self.generation != generation or self.writer_id != writer or self.client.service_instance != trace['service_instance']
                    or observed.get('instance_id') != instance or observed.get('uid') != target['uid']):
                self._error('STALE_SERVICE', '读取期间 Finnox 服务实例已改变')
            if not self._matches_route(observed):
                self._error('LED_ROUTE_UNAVAILABLE', '读取期间 LED Module 的实际控制路径已改变')
            if trace.get('status_read_attempts'):
                for device in (current, observed):
                    self._check_status_retry_writer(device, trace, generation, writer, retry[1], retry[0])
                if any((read['receipt'].get('result') or {}).get('route') != retry[0]
                       for read in trace['status_reads']):
                    self._error('STALE_STATUS_SAMPLE', '恢复期间查到不同的设备路由或启动代')
                if output and (output.result.raw.get('result') or {}).get('route') != retry[0]:
                    self._error('STALE_OUTPUT_SAMPLE', '恢复期间的输出计数来自不同路由或启动代')
            facts = status.raw
            facts.pop('output', None)
            return dict(**trace, route=route, status_valid=status.valid, status=facts,
                        output_valid=output.query_snapshot_valid if output else None,
                        output=output.raw if output else None, output_counter_error=output_error,
                        link_telemetry=link, link_telemetry_error=link_error)

    def _link_telemetry(self, handle, target, route):
        if route == 'wireless':
            parent = (target.get('network') or {}).get('wireless_route') or {}
            uid, instance = parent.get('host_uid'), parent.get('host_instance_id')
            via = (target.get('connection') or {}).get('via_device_id')
            if not uid or not instance or not via or parent.get('host_device_id') != via:
                self._error('LINK_TELEMETRY_UNAVAILABLE', '当前无线 LED Module 缺少已验证的 2.4G 接收机 实例')
            handle = invoke(self.client.sdk.device, uid, timeout=2)
            target = handle.info.raw
            if target.get('id') != via or target.get('instance_id') != instance:
                self._error('STALE_LINK_TELEMETRY', '无线 LED Module 的 2.4G 接收机 实例已变化')
        access = (target.get('network') or {}).get('access') or {}
        if (target.get('fixture') is not False or access.get('usb_connected') is not True
                or 'network.telemetry.get' not in available_operations(target)):
            self._error('LINK_TELEMETRY_UNAVAILABLE', '当前 USB 实体未开放链路计数')
        result = invoke(handle.read_link_telemetry, timeout=2)
        sample = (result.raw.get('result') or {}).get('telemetry') or {}
        if (not result.completed or result.fixture or sample.get('schema') != 'finnox.network.telemetry/1'
                or sample.get('scope') != 'local_usb_device_boot'
                or sample.get('uid') != target.get('uid') or sample.get('device_id') != target.get('id')
                or sample.get('instance_id') != target.get('instance_id')):
            self._error('STALE_LINK_TELEMETRY', '链路采样与当前 USB 实体不匹配')
        return sample

    def frame_arrivals(self):
        return self.frame_sample('frame_arrivals')

    def frame_sample(self, kind):
        """Keep the writer free while the public SDK samples the current stream."""
        methods = {'frame_arrivals': 'read_frame_arrivals', 'frame_display_counts': 'read_frame_display_counts',
                   'frame_runtime_counts': 'read_frame_runtime_counts'}
        with self.lock:
            if not self.require_real or not self.active or not self.writer_id:
                self._error('NO_ACTIVE_FRAME_STREAM', '需要正在发送真实画面的控制权')
            target = self._target(self.device['instance_id'])
            stream = target['led'].get('stream_id')
            if not stream:
                self._error('NO_ACTIVE_FRAME_STREAM', '当前没有画面流')
            instance, generation, writer = target['instance_id'], self.generation, self.writer_id
            service = self.client.service_instance
            route = (target.get('network', {}).get('access') or {}).get('current_control_path')
            read = getattr(self.client.led(target), methods[kind], None)
            if not callable(read):
                self._error('FRAME_COUNTER_UNAVAILABLE', '当前 SDK 未提供 ' + methods[kind])
        reading = invoke(read, stream, timeout=4)
        if kind == 'frame_runtime_counts':
            sample, receipt = reading, None  # SDK returns the validated host sample directly.
            matching_route = sample.get('service_instance') == service
        else:
            sample, receipt = reading.raw, reading.result.raw
            measured = (receipt.get('result') or {}).get('route') or {}
            matching_route = measured.get('uid') == target['uid'] and measured.get('kind') == route
        with self.lock:
            current = self._target(instance)
            if (self.generation != generation or self.writer_id != writer or not self.active
                    or current.get('uid') != target['uid'] or self.client.service_instance != service
                    or current['led'].get('stream_id') != stream or sample.get('stream_id') != stream
                    or not matching_route
                    or (current.get('network', {}).get('access') or {}).get('current_control_path') != route):
                raise FinnoxError('STALE_FRAME_SAMPLE', '采样期间的画面流、控制权或路由已变化',
                                  result=receipt if receipt is not None else sample)
            return dict(uid=current['uid'], service_instance=service, route=route,
                        instance_id=instance, writer_id=writer, sample=sample, receipt=receipt)

    def output_timing(self):
        """Read one SDK-validated, frozen capture without changing output."""
        with self.lock:
            if not self.require_real:
                self._error('REAL_DEVICE_REQUIRED', '输出时序采样需要真实设备')
            target = self._target((self.device or {}).get('instance_id'))
            instance, generation, writer = target['instance_id'], self.generation, self.writer_id
            handle = self.client.led(target)
            if not callable(getattr(handle, 'read_output_timing', None)):
                self._error('SDK_TIMING_UNAVAILABLE', '当前 SDK 未提供输出时序读取接口')
        sample = invoke(handle.read_output_timing, timeout=8)
        with self.lock:
            current = self._target(instance)
            observed = handle.info.raw
            if (self.generation != generation or observed.get('instance_id') != instance
                    or self.writer_id != writer):
                self._error('STALE_TIMING_CAPTURE', '采样期间设备实例或控制权已变化')
            route = ((observed.get('network') or {}).get('access') or {}).get('current_control_path')
            measured = sample.get('route') or {}
            if (not self._matches_route(observed) or measured.get('kind') != route or measured.get('uid') != current['uid']
                    or sample.get('path') != {'usb': 'wired_usb', 'wireless': 'wireless'}.get(route)):
                self._error('LED_ROUTE_UNAVAILABLE', '时序采样与当前设备控制路径不符')
            return dict(uid=current['uid'], instance_id=instance, service_instance=self.client.service_instance,
                        route=route, writer_id=writer, capture=sample)

    def stop(self, instance_id, *, expected_writer_id=None, engineering_readback=False,
             browser_page=None, browser_cause=None, cancel_playback=None):
        """Turn off the current output and return the resulting snapshot.

        Args:
            instance_id: Instance ID of the LED Module that started this output.
            expected_writer_id: Optional guard against newer writers.
            engineering_readback: Request additional device readback where available.
            browser_page: Page identity if this is a page-scoped request.
            browser_cause: Reason for a page-scoped stop.

        Raises:
            FinnoxError: The device or writer has changed or the stop fails.
        """
        with self.lock:
            self._check_epoch()
            playback = self.browser_playback
            own_playback = playback and browser_page == playback.page
            if cancel_playback:
                if not own_playback or cancel_playback != playback.token:
                    return self.snapshot(poll=False)
                self.browser_playback = None
                # A queued cancellation still matches a lease acquired by
                # this intent, but cannot affect a later manual start.
                if not self.control or self.browser_page != browser_page:
                    return self.snapshot(poll=False)
                instance_id, expected_writer_id = self.device['instance_id'], self.writer_id
            elif own_playback and expected_writer_id in (None, playback.writer):
                self.browser_playback = None
                if playback.until is not None and not self.control:
                    return self.snapshot(poll=False)
            released = self.last_release
            loss = self.route_shutdown or {}
            if (loss.get('instance_id') == instance_id and instance_id is not None
                    and not self.active and not self.control and loss.get('service_instance') == self.client.service_instance
                    and expected_writer_id in (None, loss.get('writer_id'))):
                return self.snapshot(poll=False)
            if (not self.control and not self.active and released and instance_id is not None
                    and instance_id in (released['instance_id'], (released.get('readback') or {}).get('instance_id'))
                    and released['service_instance'] == self.client.service_instance
                    and expected_writer_id in (None, released['writer_id'])):
                return self.snapshot(poll=False)
            target = self._target(instance_id, releasing=True)
            if browser_page and self.control and self.browser_page != browser_page:
                self._error('NO_WRITER', '该标签页没有当前灯光控制权')
            if expected_writer_id is not None and (not self.control or self.writer_id != expected_writer_id):
                self._error('NO_WRITER', '原长测控制权已结束，不发送新的关灯命令')
            if self.control:
                native = target.get('fixture') is False
                explicit_release = native and callable(getattr(self.control, 'release', None))
                try:
                    if browser_page:
                        self._stop_recorded(browser_cause, engineering_readback=engineering_readback)
                    else:
                        self._stop_full(engineering_readback=engineering_readback)
                except FinnoxError as error:
                    if not self.route_shutdown or not retired_route_rejection(error):
                        raise
                    return self.snapshot(poll=False)
                if not explicit_release:
                    self.last_poll = 0
                return self.snapshot(poll=native and not explicit_release)
            return self.snapshot(poll=False)

    def close(self):
        """Stop lease maintenance, attempt to stop output, and close the client."""
        self.ending.set()
        self.maintenance.join(timeout=10)
        with self.lock:
            self._check_epoch()
            if (self.active or self.control) and self.device:
                try:
                    self.stop(self.device["instance_id"], browser_page=self.browser_page,
                              browser_cause='launcher_exit')
                except FinnoxError:
                    self.active = False
            self.client.close()
