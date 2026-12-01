# File version: 0.3.66
# SPDX-License-Identifier: MIT
"""Shared LED driver settings and EmoraOS Dev Kit Manager Python SDK compatibility helpers."""

from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

# The SDK reconnects by itself (D11), keeps objects through a short offline (D5) and
# numbers writes <session>:<seq> with emoraos_manager._ids.RequestIds (D6).
SDK_DISTRIBUTION = "emoraos-manager"
SDK_PRODUCT_NAME = "EmoraOS Dev Kit Manager Python SDK"
# This release uses the same frozen LED coordinates as this paired SDK.
SDK_REQUIREMENT = "===0.4.3"
_SDK_VERSIONS = SpecifierSet(SDK_REQUIREMENT)
LED_SETTINGS_SCHEMA = "finnox.led.settings/1"
FRAME_RATES = (25, 50)
FRAME_ONLY_CODE = 'LED_TEMPLATE_REMOVED'
FRAME_ONLY_MESSAGE = '仅支持 25 或 50 Hz 全画面。请在 EmoraOS Dev Kit Manager 应用全画面设置。'


def sdk_supports(installed):
    if not isinstance(installed, str):
        return False
    try:
        value = Version(installed)
    except InvalidVersion:
        return False
    return value in _SDK_VERSIONS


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
    if (mode != 'frame' or type(fps) is not int or fps not in FRAME_RATES
            or type(period) is not int or period != (1_000_000 + fps - 1) // fps):
        return None
    effective = {key: output[key] for key in ('mode', 'fps', 'period_us', 'reservation')}
    return dict(schema=LED_SETTINGS_SCHEMA, state='active', instance_id=raw['instance_id'],
                revision=str(revision), observed_at_unix_ms=str(raw['observed_at_unix_ms']), scope=scope,
                effective=effective)
