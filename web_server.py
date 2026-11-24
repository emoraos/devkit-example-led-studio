# File version: 0.3.34
# SPDX-License-Identifier: MIT
"""Keep the desktop launcher's loopback server import and asset path stable."""

from pathlib import Path

from aibox_led.web.server import BROWSER_EXIT_CAUSES, Handler
from aibox_led.web.server import server as _server

DIST = Path(__file__).resolve().parent / "web/dist"
__all__ = ["BROWSER_EXIT_CAUSES", "DIST", "Handler", "server"]


def server(producer, port):
    """Create a loopback HTTP server using the assets next to this launcher."""
    return _server(producer, port, directory=DIST)
