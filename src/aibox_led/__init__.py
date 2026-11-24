# File version: 0.3.34
# SPDX-License-Identifier: MIT
"""Shared LED driver settings and Finnox SDK compatibility helpers."""

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

SDK_REQUIREMENT = ">=0.2.14,<0.3"
_SDK_VERSIONS = SpecifierSet(SDK_REQUIREMENT)
PERIODIC_TEMPLATE_SCHEMA = "finnox.led.template_admission/1"
LED_SETTINGS_SCHEMA = "finnox.led.settings/1"


def sdk_supports(installed):
    if not isinstance(installed, str):
        return False
    try:
        value = Version(installed)
    except InvalidVersion:
        return False
    return value in _SDK_VERSIONS


def template_queue_capacity(device):
    capacity = (device.get("led_profile") or {}).get("template_queue_capacity")
    return capacity if type(capacity) is int and capacity > 0 else None


def periodic_template_available(device, path):
    profile = (device.get("led_profile") or {}).get("periodic_template_admission")
    current = ((device.get("network") or {}).get("access") or {}).get("current_control_path")
    return (path in ("usb", "wireless") and current == path and device.get("fixture") is False
            and isinstance(profile, dict) and profile.get("schema") == PERIODIC_TEMPLATE_SCHEMA
            and isinstance(profile.get("routes"), list) and path in profile["routes"])


def unsigned(value):
    value = str(value)
    return int(value) if len(value) <= 20 and value.isascii() and value.isdecimal() else 0


def active_driver_settings(device):
    raw = device.get('led_settings')
    if (not isinstance(raw, dict) or raw.get('schema') != LED_SETTINGS_SCHEMA
            or raw.get('state') != 'active' or raw.get('instance_id') != device.get('instance_id')
            or not unsigned(raw.get('revision')) or not unsigned(raw.get('observed_at_unix_ms'))):
        return None
    scope = raw.get('scope')
    network = device.get('network') or {}
    path = (network.get('access') or {}).get('current_control_path')
    if scope is not None:
        if (not isinstance(scope, dict) or scope.get('device_uid') != device.get('uid')
                or scope.get('transport') != path):
            return None
        membership = network.get('membership') or {}
        if path == 'wireless' and (scope.get('receiver_uid') != membership.get('host_uid')
                                   or scope.get('network_id') != membership.get('network_id')):
            return None
    output = raw.get('effective')
    if not isinstance(output, dict) or 'reservation' not in output:
        return None
    revision = output.get('revision', raw['revision'])
    if not 0 < unsigned(revision) <= unsigned(raw['revision']):
        return None
    mode, fps, period = output.get('mode'), output.get('fps'), output.get('period_us')
    if (mode not in ('frame', 'effect') or type(fps) is not int or fps not in (2, 10, 25, 50)
            or (mode == 'frame' and fps not in (25, 50))
            or type(period) is not int or period != (1_000_000 + fps - 1) // fps):
        return None
    return dict(schema=LED_SETTINGS_SCHEMA, state='active', instance_id=raw['instance_id'],
                revision=str(revision), observed_at_unix_ms=str(raw['observed_at_unix_ms']), scope=scope,
                effective={key: output[key] for key in ('mode', 'fps', 'period_us', 'reservation')})
