# LED Studio

[简体中文](README.zh-CN.md)

Draw a comet on a 64 × 64 canvas or configure an on-device effect. The 8 × 8 preview uses a fixed display brightness. Live output follows the settings in Finnox Device Manager.

## Preview without a device

From the repository root, run:

```sh
python3 -m http.server 8080 --bind 127.0.0.1 --directory web/dist
```

Open [Offline preview](http://127.0.0.1:8080/?preview=1). Move the pointer or enable **Auto-draw**. The offline preview needs no SDK, broker or hardware.

## Control a lamp

Install Python 3.11 or newer. Obtain the Finnox Python SDK wheel from your Finnox Device Manager distribution. If its filename is just `finnox_sdk.whl`, use the release's versioned filename. For example, the wheel for SDK 0.2.18 is `finnox_sdk-0.2.18-py3-none-any.whl`.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install /path/to/finnox_sdk-0.2.18-py3-none-any.whl '.[test]'
```

1. In Finnox Device Manager, discover the lamp and apply its output mode and rate. Export an operator application access file. Keep it outside this repository.
2. Run `python launch.py --access /path/to/app-access.json --open-browser`.
3. Select the lamp by its full hardware ID and click **Start output**. Use **Turn off** when finished.

Optional launcher flags include `--uid` (complete 24-character hexadecimal ID), `--route usb|wireless` (require the current route) and `--web-port`. The launcher stays up until stopped. For a time-limited test, pass `--runtime` with 10 to 86400 seconds. Use `--allow-fixture` only for a Finnox software fixture. See `python launch.py --help`.

| Mode | Controls |
| --- | --- |
| Live frames | Comet canvas, trail and color timing, lamp brightness from 0 to 255 |
| On-device effects | Supported effects, colors, timing, direction and brightness. Double dip appears when supported by the lamp. |

Open **Diagnostics** to check the driver settings and frame counters. Driver submission, lamp acceptance and verified electrical output are separate measurements. After a lamp reconnects, wait for settings for its new connection, then start output manually.

## Develop and test

Browser code is in `web/dist/`. The local server and producer are in `web_server.py` and `src/aibox_led/`. The browser talks to the local producer over HTTP. The producer uses the Finnox SDK for MQTT and device operations.

```sh
node --test web/tests/protocol.test.mjs
python -m playwright install chromium
python -m pytest
python -m pip install build
python -m build
```

The tests use synthetic lamp states and loopback HTTP. The installed wheel preserves the `share/aibox-led-studio/launch.py` entry point and the `aibox-led-soak` command.

[MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md)
