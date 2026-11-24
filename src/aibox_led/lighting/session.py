# File version: 0.3.34
# SPDX-License-Identifier: MIT
"""Open a scoped, headless lamp session for common output operations."""

from contextlib import ExitStack, contextmanager
import re
import time

from ..connection import FinnoxClient, FinnoxError
from .controller import FinnoxProducer, _validate_frame


class Lamp:
    """A lamp returned by open_lamp(), using Finnox Device Manager's mode and rate."""

    def __init__(self, producer):
        self._producer = producer
        self._output = None
        self._sequence = 0

    def _driver(self, state, mode=None):
        driver = state["driver_settings"]
        if not driver:
            raise FinnoxError("LED_SETTINGS_NOT_ACTIVE", "Apply output settings in Finnox Device Manager")
        if mode and driver["effective"]["mode"] != mode:
            raise FinnoxError("LED_SETTINGS_MODE_MISMATCH", f"Apply {mode} mode in Finnox Device Manager")
        return driver

    def _start(self, mode, settings):
        state = self._producer.snapshot()
        driver = self._driver(state, mode)
        instance = state["selected"]["instance_id"]
        self._output = self._producer.start(settings, instance, settings_revision=driver["revision"])
        self._sequence = 0

    @property
    def period_us(self):
        """The current output period in microseconds."""
        state = self._output or self._producer.snapshot()
        return self._driver(state)["effective"]["period_us"]

    def solid(self, color, *, brightness=24):
        """Set a solid #RRGGBB color using the current on-device effect mode.

        Args:
            color: RGB color in #RRGGBB notation.
            brightness: Lamp brightness as an integer from 0 to 255.

        Raises:
            FinnoxError: The selected device, writer or solid effect is unavailable.
        """
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise FinnoxError("INVALID_ARGUMENT", "Color must use #RRGGBB notation")
        channels = list(bytes.fromhex(color[1:]))
        artwork = dict(effect="solid", color=channels, color2=[0, 0, 0], brightness=brightness,
                       period_ms=1000, transition_ms=0, direction=1, form=8, keep_phase=False)
        if self._output is None:
            self._start("effect", artwork)
        else:
            state = self._output
            driver = self._driver(state, "effect")
            self._output = self._producer.update(
                artwork, state["selected"]["instance_id"], settings_revision=driver["revision"],
                expected_writer_id=state["writer_id"],
            )

    def frame(self, rgb):
        """Submit one 8 × 8 frame and return the original queue receipt.

        Args:
            rgb: Iterable of 192 integers from 0 to 255, in row-major RGB order
                from the top left, with brightness already applied.

        Raises:
            FinnoxError: The mode, stream, writer or frame is invalid.
        """
        try:
            channels = list(rgb)
        except TypeError as error:
            raise FinnoxError("INVALID_FRAME", "Frame must contain 192 RGB channels") from error
        if self._output is None:
            _validate_frame(channels)
            self._start("frame", {"brightness": 255})
        state = self._output
        self._driver(state, "frame")
        target = state["selected"]
        sequence = self._sequence
        self._sequence += 1
        return self._producer.frame({
            "instance_id": target["instance_id"], "stream_id": target["led"]["stream_id"],
            "sequence": sequence, "created_at_unix_ms": time.time_ns() // 1_000_000,
            "rgb": channels,
        })

    def off(self):
        """Request off for this writer and return its snapshot, if output started."""
        if self._output is not None:
            state = self._output
            result = self._producer.stop(
                state["selected"]["instance_id"], expected_writer_id=state["writer_id"],
            )
            self._output = None
            return result
        return None


@contextmanager
def open_lamp(access_file, uid, *, route=None, allow_fixture=False):
    """Open one Finnox lamp and close its writer and connection on scope exit.

    Args:
        access_file: Path to the exported Finnox operator access JSON.
        uid: Full 24-character hexadecimal hardware UID.
        route: Optional required current route, "usb" or "wireless".
        allow_fixture: Explicit opt-in for a software fixture.

    Yields:
        Lamp bound to the chosen Finnox device.

    Raises:
        ValueError: The hardware UID or requested route is invalid.
        FinnoxError: The service, lamp or route is unavailable.
    """
    if not isinstance(uid, str) or not re.fullmatch(r"[0-9a-fA-F]{24}", uid):
        raise ValueError("uid must contain 24 hexadecimal characters")
    if route not in (None, "usb", "wireless"):
        raise ValueError("route must be usb or wireless")
    with ExitStack() as resources:
        client = FinnoxClient(access_file, allow_fixture=allow_fixture)
        resources.callback(client.close)
        producer = FinnoxProducer(client, uid=uid, route=route, require_real=not allow_fixture)
        resources.callback(producer.close)
        yield Lamp(producer)
