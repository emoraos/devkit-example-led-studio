# File version: 0.3.34
# SPDX-License-Identifier: MIT
"""Compatibility import for :mod:`aibox_led.diagnostics.soak`."""

import sys

from .diagnostics import soak as _implementation


sys.modules[__name__] = _implementation
