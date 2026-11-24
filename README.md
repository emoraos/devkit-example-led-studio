# LED Studio

<!-- File version: 0.3.36 -->

[简体中文](README.zh-CN.md)

LED Studio draws on a 64 × 64 canvas and sends 8 × 8 RGB frames to a Finnox lamp. It can also run effects on the lamp. A Python program can use the same lamp controller as the browser.

## Get the source

Install Git and Python 3.11 or newer. Install Node.js 20 or newer if you plan to run the JavaScript tests.

```sh
git clone git@github.com:emoraos/devkit-example-led-studio.git
cd devkit-example-led-studio
```

## Try the offline preview

```sh
python3 -m http.server 8080 --bind 127.0.0.1 --directory web/dist
```

Open [the offline preview](http://127.0.0.1:8080/?preview=1). Move the pointer or turn on **Auto-draw**. You should see the canvas and the 8 × 8 preview animate. This path needs no SDK, broker or lamp. Press Ctrl+C to stop the server.

## Install for live control

Use Finnox Device Manager with a discovered lamp and a working USB or wireless route. From its developer package, obtain the public Finnox SDK wheel and set `FINNOX_SDK_WHEEL` to its full path. If the desktop bundle calls it `finnox_sdk.whl`, first use the versioned filename from that SDK release, for example `finnox_sdk-0.2.18-py3-none-any.whl`.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install "$FINNOX_SDK_WHEEL" '.[test]'
```

The supported SDK range is `>=0.2.14,<0.3`. In Finnox Device Manager, apply the desired lamp mode and rate and export an **operator** application access JSON. Set `FINNOX_APP_ACCESS` to this file's path and `FINNOX_LED_UID` to the lamp's full 24-character hexadecimal UID. Keep the access file outside the checkout.

### Browser

```sh
python launch.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --require-real --open-browser
```

The launcher prints a loopback URL. Click **Start output** and use **Turn off** when finished. Press Ctrl+C to stop the launcher. `--route usb|wireless` checks the current route. `--web-port 0` picks a free port. `--runtime 10..86400` sets an optional test limit in seconds.

Start submits the current template values. Editing before Start only changes the preview. Live edits take effect under the existing writer. The diagnostics row for the first template keeps the original Start receipt even after live edits. Closing the tab requests release of its writer. If the release request is lost, Studio reclaims the writer after eight seconds without a browser heartbeat.

### Python without a browser

Apply **On-device effects** at a supported rate in Finnox Device Manager. The lamp should show dim amber for one second and then turn off.

```python
from os import environ
from time import sleep
from aibox_led.lighting import open_lamp

with open_lamp(environ["FINNOX_APP_ACCESS"], environ["FINNOX_LED_UID"]) as lamp:
    lamp.solid("#ff6400", brightness=24)
    sleep(1)
```

Try the runnable script in either mode. Apply **Live frames** before running the first command. Apply **On-device effects** before running the second.

```sh
python examples/control_lamp.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --mode frame
```

The frame run queues a dim amber picture for one second. At 25 Hz a typical run prints `Frames queued: 25/25` and `Stop returned.`

```sh
python examples/control_lamp.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --mode effect
```

That run prints `Effect submitted: solid` and `Stop returned.` The console reports API results. Check the lamp or device output evidence to verify the physical display. The script releases its writer and closes its SDK connection on exit. `--allow-fixture` is for an explicit Finnox software fixture.

## Python API

Use `open_lamp(access_file, uid)` from `aibox_led.lighting` for common tasks. The session uses the current driver mode and rate. Call `lamp.solid(color, brightness=24)` in effect mode or `lamp.frame(rgb)` in frame mode. `lamp.frame()` returns the queue receipt. Pace repeated calls with `lamp.period_us`, in microseconds. Use `lamp.off()` to end output before leaving the `with` block. The block also releases resources on an exception.

For control with explicit instance and writer IDs, import `FinnoxClient` and `FinnoxError` from `aibox_led.connection` and `FinnoxProducer` from `aibox_led.lighting`. Imports start no service or connection. Earlier imports from `aibox_led.finnox_client`, `aibox_led.finnox_producer`, `aibox_led.soak` and `aibox_led.soak_evidence` continue to resolve.

| Call | Contract |
| --- | --- |
| `FinnoxClient(access_file)` and `catalog()` | Connect via the SDK using the operator access file. The catalog returns LED actuator entries. |
| `FinnoxProducer(client, uid=...)` and `snapshot()` | Select a lamp by hardware UID. Read the current instance, active driver settings, route and writer. Set `require_real=True` for a specific physical lamp. |
| `start(settings, instance_id, settings_revision=...)` | Acquire the current writer. Use the instance and revision string from the latest snapshot. Brightness is an integer from 0 to 255. For an effect, supply the supported effect name, two RGB lists of three integers from 0 to 255, period and transition in milliseconds, direction `1` or `-1`, form `1..16`, and boolean `keep_phase`. Device capability limits apply. `update(...)` changes artwork under the current writer. |
| `frame(body)` | Supply the current instance and stream IDs, increasing sequence, frame creation time in Unix milliseconds, and 192 integer RGB channels from 0 to 255 in logical row-major order from top left. Apply frame brightness to those channels once and pace sends at `effective.period_us` in microseconds. The receipt reports queue admission and a reason when skipped. The SDK frame TTL is 200 ms. |
| `stop(instance_id, expected_writer_id=...)`, then `close()` | Request off and inspect the returned snapshot for available release evidence. Preserve the writer ID returned by `start`. `close()` stops maintenance, attempts outstanding release and closes the client. If producer construction fails, close the client directly. |

Catch `FinnoxError` and check `code` and `request_id` when available. On an unknown outcome, check the original request evidence before trying another write. After a reconnect, read the new instance and settings, then start again. Keep driver mode and rate changes in Finnox Device Manager.

## Source layout

| Path | Purpose |
| --- | --- |
| [`src/aibox_led/connection/`](src/aibox_led/connection/) | Finnox SDK connection, device discovery, state reads and connection cleanup |
| [`src/aibox_led/lighting/`](src/aibox_led/lighting/) | Shared lamp selection, lease, frame, effect and off implementation |
| [`src/aibox_led/web/`](src/aibox_led/web/) and [`web/dist/`](web/dist/) | Loopback HTTP adapter and browser assets |
| [`src/aibox_led/diagnostics/`](src/aibox_led/diagnostics/) | Long-run client and evidence writer |
| [`examples/`](examples/) and [`tests/`](tests/) | Headless lamp example and Python/Chromium tests |

The wheel retains the Finnox desktop launcher at `share/aibox-led-studio/launch.py` with its adjacent assets and the `aibox-led-soak` console command.

## Test and build

```sh
node --test web/tests/protocol.test.mjs
python -m playwright install chromium
python -m pytest
python tools/check_file_versions.py
python -m pip install build
python -m build
aibox-led-soak --help
```

The repository tests use synthetic lamps, a loopback server and controllable time. They cover preview, UI actions, launch lifetime, compatibility imports and asset lookup. A separate Finnox fixture can verify SDK connections, frame and template submission and writer cleanup. Actual USB/RF behavior, display output and performance require a physical test.

## File versions

[`file_versions.json`](file_versions.json) lists the last release or independent revision with a substantive change to each Git-tracked file, including itself. Commentable files carry a matching `File version:` line near the top. JSON and license or third-party text use the manifest alone. Keep an unchanged file's version when releasing related files. For independent changes use a suffix such as `0.3.34-doc.1`.

When a file changes substantially, update its manifest entry and inline version if applicable. Add new paths and remove old ones as part of the same change, and update the manifest's own version for changes to the manifest. Stage the paths before running `python tools/check_file_versions.py`. It compares the manifest to `git ls-files` and checks the inline markers. Inspect a file's revision history with `git log --follow -- <path>`.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| The preview cannot open | Serve `web/dist` from the checkout and use the URL ending in `?preview=1`. |
| SDK install fails | Use the SDK wheel's versioned filename, the supported SDK range and the current virtual environment. |
| No lamp or no active settings | Check the full UID, operator access, active USB/RF route and applied settings in Device Manager. |
| Busy, stale instance or unknown result | Read the current writer and instance. Check the original result for uncertain writes. Start explicitly once the current route and settings are ready. |

[MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [Google release preparation guide](https://opensource.google/documentation/reference/releasing/preparing) · [Google Python style guide](https://google.github.io/styleguide/pyguide.html)
