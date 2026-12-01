# File version: 0.3.66
# SPDX-License-Identifier: MIT
"""Display a dim RGB frame or one user-coordinate pixel using the public SDK."""
import argparse
import sys
import time

from emoraos_manager import Client, FinnoxError


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("access", help="Operator app-access.json exported by EmoraOS Dev Kit Manager")
    parser.add_argument("uid", help="Full 24-hex hardware UID of the LED Module")
    parser.add_argument("--point", nargs=2, type=int, choices=range(1, 9), metavar=("X", "Y"),
                        help="Set one LED Module pixel, with X and Y from 1 to 8")
    args = parser.parse_args()
    rgb = (24, 8, 0)
    if args.point is None:
        frame = bytes(rgb) * 64
    else:
        try:
            from emoraos_manager import pixel_frame
        except ImportError:
            parser.error("--point requires the LED coordinate helper from the matching Manager Python SDK")
        frame = pixel_frame(*args.point, rgb)
    queued = 0
    try:
        with Client(args.access) as client:
            if client.connection.scope != "operator":
                raise FinnoxError("READ_ONLY_ACCESS", "LED output requires an operator connection file")
            led = client.led(args.uid)
            settings = led.read_settings()
            if settings["state"] != "active":
                raise FinnoxError("LED_SETTINGS_NOT_ACTIVE", "Apply full-frame settings in EmoraOS Dev Kit Manager")
            with led.control(mode="frame", fps=settings["effective"]["fps"],
                             route=settings["scope"]["transport"]) as control:
                start, next_slot = time.monotonic(), 0
                try:
                    while next_slot < control.fps:
                        now = time.monotonic()
                        wait = start + next_slot / control.fps - now
                        if wait > 0:
                            time.sleep(wait)
                            continue
                        slot = max(next_slot, int((now - start) * control.fps))
                        if slot >= control.fps:
                            break
                        next_slot = slot + 1
                        queued += int(control.frame(frame).queued)
                finally:
                    released = control.release()
    except FinnoxError as error:
        print(f"{error.code}: {error} (request_id={error.request_id or 'unknown'})", file=sys.stderr)
        return 1
    print(f"Frames queued by SDK: {queued}")
    if released and released.applied and (released.raw.get("result") or {}).get("output_stopped") is True:
        print(f"STOP confirmed: {released.request_id}")
        return 0
    print(f"STOP unconfirmed: {released.request_id if released else 'unknown'}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
