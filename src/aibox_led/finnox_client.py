# File version: 0.3.34
# SPDX-License-Identifier: MIT
"""Compatibility import for :mod:`aibox_led.connection.client`."""

import sys

from .connection import client as _implementation


sys.modules[__name__] = _implementation
