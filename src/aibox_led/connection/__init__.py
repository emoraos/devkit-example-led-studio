# File version: 0.3.34
# SPDX-License-Identifier: MIT
"""Connect to Finnox, discover lamps and close the SDK session."""

from .client import FinnoxClient, FinnoxError

__all__ = ["FinnoxClient", "FinnoxError"]
