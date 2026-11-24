# File version: 0.3.34
# SPDX-License-Identifier: MIT
"""Compatibility import for :mod:`aibox_led.lighting.controller`."""

import sys

from .lighting import controller as _implementation


sys.modules[__name__] = _implementation
