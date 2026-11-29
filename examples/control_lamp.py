# File version: 0.3.58
# SPDX-License-Identifier: MIT
"""Send RGB frames to an LED Module through the EmoraOS Dev Kit Manager Python SDK."""

import argparse
import math
import sys
import time

from aibox_led.connection import FinnoxError
from aibox_led import FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE
from aibox_led.lighting import open_lamp


def main():
    """Run one frame stream, release its writer and close the Finnox connection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--access", required=True, help="Operator access JSON exported by EmoraOS Dev Kit Manager")
    parser.add_argument("--uid", required=True, help="Full 24-hex hardware UID")
    parser.add_argument("--route", choices=("usb", "wireless"), help="Require the current USB or wireless route")
    parser.add_argument("--seconds", type=float, default=1)
    parser.add_argument("--mode", default="frame", help=argparse.SUPPRESS)
    parser.add_argument("--effect", help=argparse.SUPPRESS)
    parser.add_argument("--double-dip", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--allow-fixture", action="store_true", help="Permit a local Finnox fixture")
    args = parser.parse_args()
    if args.mode != "frame" or args.effect is not None or args.double_dip:
        parser.error(f"{FRAME_ONLY_CODE}: {FRAME_ONLY_MESSAGE}")
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be positive and finite")

    try:
        with open_lamp(args.access, args.uid, route=args.route, allow_fixture=args.allow_fixture) as lamp:
            period = lamp.period_us / 1_000_000
            deadline = time.monotonic() + args.seconds
            queued = attempted = 0
            while time.monotonic() < deadline:
                receipt = lamp.frame([24, 9, 0] * 64)
                queued += receipt["accepted"]
                attempted += 1
                time.sleep(min(period, max(0, deadline - time.monotonic())))
            print(f"Frames queued: {queued}/{attempted}")
            lamp.off()
            print("Stop returned.")
    except FinnoxError as error:
        print(f"{error.code}: {error}", file=sys.stderr)
        return 1
    except ValueError as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
