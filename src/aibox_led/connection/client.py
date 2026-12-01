# File version: 0.3.65
# SPDX-License-Identifier: MIT
"""Discover Finnox lamps and manage connections through the public SDK.

Creating a client connects to the Finnox service. Device operations,
request results, leases and frame numbering use the EmoraOS Dev Kit Manager Python SDK.
"""
from __future__ import annotations

import copy
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import time

from emoraos_manager import Client, FinnoxError as SDKError, Led

from .. import (FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE, SDK_DISTRIBUTION, SDK_PRODUCT_NAME,
                SDK_REQUIREMENT, active_driver_settings, sdk_supports)


ADAPTER_DETAILS_PENDING = 'LED_ADAPTER_DETAILS_UNCONFIRMED'
ADAPTER_DETAILS_MESSAGE = 'LED Studio 正在重新读取 LED Module 的控制能力。确认后即可开始输出。'


def is_real_lamp(device):
    return (device.get('fixture') is False and 'actuator' in (device.get('roles') or ())
            and (device.get('led_profile') or {}).get('id') == 'finnox.led/1')


def adapter_details_pending(device):
    """A compact catalog row identifies a real lamp but grants no control capability."""
    return (device.get('details_omitted') is True and 'led_profile' not in device
            and device.get('fixture') is False and device.get('category') == 'light'
            and 'actuator' in (device.get('roles') or ())
            and any(op.get('id') in ('led.control', 'led.status.get') for op in device.get('operations', ())))


def has_wireless_route_status(access):
    """Identify the service contract by field presence, including explicit null."""
    return 'control_block_reason' in access or 'wireless_receiver' in access


def confirmed_control_route(access):
    mode_and_path = access.get('mode'), access.get('current_control_path')
    return access.get('business_ready') is True and mode_and_path in (('wired', 'usb'), ('wireless', 'wireless'))


def wireless_output_blocker(lamp, receivers):
    """Infer a route hint for Finnox releases without the receiver contract."""
    network = lamp.get('network') or {}
    access = network.get('access') or {}
    if (network.get('schema') != 'finnox.network.view/1' or not lamp.get('enabled', True)
            or has_wireless_route_status(access)
            or access.get('mode') != 'wireless' or access.get('mode_saved') is not True
            or access.get('current_control_path') != 'none' or access.get('business_ready') is not False):
        return None
    membership = network.get('membership') or {}
    joined = membership.get('state') == 'joined'
    owner = membership.get('host_uid') if joined else None
    network_id = membership.get('network_id') if joined else None
    if owner and any(host['uid'] == owner and host.get('connection', {}).get('reason') == 'USB_RECONNECTING'
                     for host in receivers):
        return 'receiver_reconnecting'
    connected = [host for host in receivers if host.get('connection', {}).get('state') == 'connected']
    if not connected:
        return 'receiver_unavailable'
    host_networks = [(host.get('network') or {}).get('host') or {} for host in connected]
    if network_id and all(host.get('uid') and host.get('network_id') and host['network_id'] != network_id
                          for host in host_networks):
        return 'different_network'
    return None


WIRELESS_BINDING_FIELDS = ("uid", "host_uid", "host_instance_id", "network_id", "slot",
                           "binding_generation", "target_boot")


def wireless_binding(route):
    if route.get("kind") != "wireless" or any(not route.get(key) for key in WIRELESS_BINDING_FIELDS):
        return None
    return tuple(str(route[key]) for key in WIRELESS_BINDING_FIELDS)


class FinnoxError(RuntimeError):
    """A Finnox operation error with its original code and request evidence.

    Attributes:
        code: Machine-readable error code.
        request_id: ID of the original request when available.
        result: Original result data, or None if the service supplied no result.
    """
    def __init__(self, code, message, *, request_id="", result=None, next_step="",
                 release_result=None, startup_writer_id=None, startup_status=None, cause_code=None):
        super().__init__(message)
        self.code, self.request_id = code, request_id or ""
        self.result, self.next_step = copy.deepcopy(result), next_step
        self.cause_code = cause_code
        self.release_result = release_result
        self.startup_writer_id, self.startup_status = startup_writer_id, startup_status
        self.readback = None
        self.startup_cleanup = None
        self.retained_writer = None
        self.retry_after_us = None

    def public(self):
        """Return a JSON-compatible error for presentation or logging."""
        value = {"code": self.code, "message": str(self), "request_id": self.request_id}
        if self.cause_code:
            value["cause_code"] = self.cause_code
        if self.result is not None:
            value["result"] = copy.deepcopy(self.result)
        if self.readback is not None:
            value["readback"] = self.readback
        if self.release_result is not None:
            value["release_result"] = copy.deepcopy(self.release_result)
        if self.startup_cleanup is not None:
            value["startup_cleanup"] = copy.deepcopy(self.startup_cleanup)
        if self.next_step:
            value["next_step"] = self.next_step
        if self.retained_writer:
            value["retained_writer_id"] = self.retained_writer
        if self.retry_after_us is not None:
            value['retry_after_us'] = self.retry_after_us
        return value


def result_receipt(result):
    return dict(request_id=result.request_id, status=result.status, command_id=result.command_id,
                expires_at_unix_ms=result.expires_at_unix_ms, fixture=result.fixture,
                device_applied=result.device_applied, reason=result.reason, response=result.raw)


def invoke(method, *args, query_unknown_original=False, **kwargs):
    try:
        return method(*args, **kwargs)
    except SDKError as error:
        result = error.result
        if query_unknown_original and result is not None and result.unknown:
            try:
                result = result.query(timeout=4)
            except SDKError:
                # Keep the original result when the readback fails.
                pass
        released = getattr(error, "release_result", None)
        writer = getattr(error, "writer_id", None)
        raise FinnoxError(error.code, error.reason, request_id=error.request_id,
                          result=result.raw if result else None,
                          release_result=result_receipt(released) if released is not None else None,
                          startup_writer_id=writer, startup_status=result.status if result is not None else None,
                          next_step=error.next_step) from None


class FinnoxClient:
    """An operator connection to a Finnox service using a public access file."""

    def __init__(self, access_file, *, connect_timeout=8, allow_fixture=False):
        """Connect to the service described by the access file.

        Args:
            access_file: Path to an exported Finnox operator access JSON file.
            connect_timeout: Connection timeout in seconds.
            allow_fixture: Permit Finnox software fixtures for local testing.

        Raises:
            FinnoxError: The SDK is incompatible, connection fails, or the
                access file does not grant operator scope.
        """
        try:
            installed = version(SDK_DISTRIBUTION)
        except PackageNotFoundError:
            installed = None
        if not sdk_supports(installed):
            raise FinnoxError('SDK_VERSION', f'需要 {SDK_PRODUCT_NAME}（{SDK_DISTRIBUTION}{SDK_REQUIREMENT}）')
        self.sdk_version = installed
        self.active_control_api = callable(getattr(Led, 'read_settings', None))
        path = Path(access_file).expanduser()
        self.sdk = invoke(Client, path, timeout=connect_timeout, allow_fixture=allow_fixture)
        self.closed = False
        self._selected = {}
        connection = self.sdk.connection
        self.gateway_id, self.scope = connection.gateway_id, connection.scope
        if self.scope != "operator":
            self.close()
            raise FinnoxError("INVALID_SCOPE", "灯光控制需要 Finnox operator 应用凭据")

    @property
    def service_instance(self):
        return self.sdk.service_instance

    def summary(self):
        value = self.sdk.connection
        return dict(gateway_id=value.gateway_id, client_scope=value.scope,
                    connected=value.connected and value.subscribed and not value.closed,
                    online=value.online and not value.closed,
                    service_instance=value.service_instance, generation=value.generation)

    def reconnect(self):
        invoke(self.sdk.reconnect)
        self._selected.clear()

    def catalog(self):
        """Return the current LED actuator entries, including device and boot identity."""
        devices = invoke(self.sdk.devices)
        receivers = [d.raw for d in devices if not d.fixture and d.enabled
                     and ("receiver" in d.roles or "gateway" in d.roles)]
        lamps = []
        for device in devices:
            if 'actuator' not in device.roles:
                continue
            lamp = device.raw
            if is_real_lamp(lamp):
                blocker = wireless_output_blocker(lamp, receivers)
                if blocker:
                    lamp['studio_output_route_blocker'] = blocker
            elif not any(name.startswith(('led.', 'light.')) for name in device.operations):
                continue
            lamps.append(lamp)
        return lamps

    def led(self, target):
        current = self._selected.get(target["id"])
        if current is None or current.info.instance_id != target["instance_id"]:
            current = invoke(self.sdk.led, target["uid"])
            if current.info.id != target["id"] or current.info.instance_id != target["instance_id"]:
                raise FinnoxError("STALE_DEVICE", "设备实例已改变，请刷新目录并重新选择")
            self._selected[target["id"]] = current
        return current

    def refresh_device(self, target, *, timeout=4):
        handle = self.led(target)
        until = time.monotonic() + timeout
        info = invoke(handle.refresh, timeout=timeout)
        observed = info.raw
        if ('led_settings' not in observed and 'led.settings.get' in info.operations
                and callable(getattr(handle, 'read_settings', None))):
            remaining = until - time.monotonic()
            if remaining > 0:
                observed['led_settings'] = invoke(handle.read_settings, timeout=remaining)
        return observed

    def active_control(self, target, admission, *, route, authorize=None):
        if not self.active_control_api:
            raise FinnoxError('LED_SETTINGS_SDK_UNAVAILABLE', f'当前 {SDK_PRODUCT_NAME} 未提供按驱动设置申请灯光控制权的接口')
        handle = self.led(target)
        # The admission-aware SDK refreshes this public DeviceInfo when it
        # constructs the context and binds that revision to configure.
        context = invoke(handle.control, lease_ms=5000, route=route)
        if adapter_details_pending(handle.info.raw):
            raise FinnoxError(ADAPTER_DETAILS_PENDING, ADAPTER_DETAILS_MESSAGE)
        if context.mode != 'frame':
            raise FinnoxError(FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE)
        if active_driver_settings(handle.info.raw) != admission:
            raise FinnoxError('LED_SETTINGS_CHANGED', '申请控制权时读到的生效设置已改变，请重新开始')
        if authorize:
            authorize(handle.info.raw)
        return context

    def read_wireless_release_state(self, prior, *, service, generation, timeout, reselect_receiver=False):
        """Refresh proof of the original binding via the same receiver, then read the LED."""
        binding = wireless_binding(prior)
        until = time.monotonic() + timeout

        def remaining():
            current = self.summary()
            if (current["generation"] != generation or current["service_instance"] != service
                    or not current["connected"] or not current["online"]):
                raise FinnoxError("STALE_SERVICE", "关断读回期间 Finnox 服务已改变或离线")
            left = until - time.monotonic()
            if left <= 0:
                raise FinnoxError("RELEASE_READBACK_TIMEOUT", "关断后状态读回超时")
            return left

        lookup = getattr(self.sdk, "host", None)
        if not binding or not callable(lookup):
            raise FinnoxError("WIRELESS_READBACK_UNAVAILABLE", "缺少原无线绑定或 2.4G 接收机 读取能力")
        host = invoke(lookup, prior["host_uid"], timeout=remaining())
        if (host.info.raw.get("fixture") is not False
                or (reselect_receiver and host.info.raw.get("uid") != prior["host_uid"])
                or (not reselect_receiver and host.info.instance_id != prior["host_instance_id"])):
            raise FinnoxError("RECEIVER_CHANGED", "原 2.4G 接收机 实例已改变")
        if reselect_receiver:
            binding = wireless_binding({**prior, "host_instance_id":host.info.instance_id})
        connect = getattr(host, "connect_wireless_led", None)
        if not callable(connect):
            raise FinnoxError("WIRELESS_READBACK_UNAVAILABLE", "当前 SDK 不支持核验 LED Module 的无线控制路径")
        transaction = invoke(connect, prior["uid"], timeout=remaining())
        invoke(transaction.result.raise_for_status)
        reply = transaction.raw.get("result") or {}
        route, instance = reply.get("route") or {}, reply.get("result_instance_id")
        peer = route.get("rf_peer_epoch")
        if (not transaction.completed or transaction.result.service_instance != service or not instance or not peer
                or wireless_binding(route) != binding):
            raise FinnoxError("WIRELESS_BINDING_CHANGED", "当前无线绑定或 LED Module 的启动代与原关断不符")

        led = invoke(self.sdk.led, prior["uid"], timeout=remaining())
        if led.info.instance_id != instance or led.info.raw.get("fixture") is not False:
            raise FinnoxError("STALE_DEVICE", "当前 LED Module 实例与经 2.4G 接收机 核验的实例不符")
        status = invoke(led.read_status, timeout=remaining())
        current = invoke(led.refresh, timeout=remaining()).raw
        network = current.get("network") or {}
        catalog_route = network.get("wireless_route") or {}
        status_reply = status.result.raw.get("result") or {}
        original = status_reply.get("original_operation") or {}
        status_route = status_reply.get("route") or {}
        facts = status.raw
        stamp = facts.get("device_time") or {}
        remaining()
        if (not status.valid or status.result.service_instance != service
                or status.result.instance_id != instance or current.get("instance_id") != instance
                or current.get("uid") != prior["uid"] or current.get("fixture") is not False
                or (network.get("access") or {}).get("current_control_path") != "wireless"
                or wireless_binding(catalog_route) != binding or str(catalog_route.get("rf_peer_epoch")) != str(peer)
                or status_route.get("kind") != "wireless" or status_route.get("uid") != prior["uid"]
                or not original.get("operation") or str(original.get("owner_generation")) != str(peer)
                or stamp.get("clock_domain") != "device_boot_ms"
                or str(status_route.get("boot")) != binding[-1] or str(original.get("boot")) != binding[-1]
                or str(stamp.get("boot")) != binding[-1]):
            raise FinnoxError("WIRELESS_READBACK_MISMATCH", "状态读回与已核验的无线 LED Module 不符", result=status.result.raw)
        facts.pop("output", None)
        evidence = dict(uid=prior["uid"], instance_id=instance, service_instance=service,
                        route="wireless", status_valid=True, status=facts,
                        wireless_route=catalog_route, status_receipt=status_reply, status_response=status.result.raw)
        self._selected[current["id"]] = led
        return current, evidence

    def forget(self, device_id):
        self._selected.pop(device_id, None)

    def observed(self, device_id, *, led=False):
        current = self._selected.get(device_id)
        if current is None:
            return None
        try:
            events = invoke(current.observed)
        except FinnoxError as error:
            if error.code in {'STALE_DEVICE', 'STALE_CONNECTION'}:
                self.forget(device_id)
                return None
            raise
        field = "led" if led else "light"
        for event in reversed(events):
            value = event.raw
            if field in value:
                return value
        return None

    def observed_native_output(self, target):
        observed = self.observed(target["id"], led=True)
        if (observed and observed.get("schema") == "finnox.cap.led.output/1"
                and observed.get("service_instance") == self.service_instance
                and observed.get("device_id") == target["id"]
                and observed.get("hardware_id") == target["uid"]
                and observed.get("instance_id") == target["instance_id"]
                and observed.get("fixture") is False):
            return observed.get("led")
        return None

    def legacy_light(self, target, *, on, brightness_percent):
        return invoke(self.led(target).set_legacy_light,
                      on=on, brightness_percent=brightness_percent)

    def close(self):
        """Close this client's SDK connection. A repeated call has no effect."""
        if not self.closed:
            self.closed = True
            invoke(self.sdk.close)
