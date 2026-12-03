# LED Studio

<!-- File version: 0.3.69 -->

[简体中文](README.zh-CN.md)

LED Studio draws on a 64 × 64 canvas and sends 8 × 8 RGB frames to an EmoraOS Dev Kit LED Module. The browser and Python examples use the same controller.

## Get the source

Install Git and Python 3.11 or newer. Install Node.js 20 or newer if you plan to run the JavaScript tests.

Open the LED Studio source checkout supplied with your release. For a repeatable EmoraOS Dev Kit Manager bundle build, use the LED Studio commit recorded in the release handoff. LED Studio 0.3.66 uses frozen coordinate revision 3 and requires the paired EmoraOS Dev Kit Manager Python SDK 0.4.3.

## Try the offline preview

```sh
python3 -m http.server 8080 --bind 127.0.0.1 --directory web/dist
```

Open [the offline preview](http://127.0.0.1:8080/?preview=1). Move the pointer or turn on **Auto-draw**. You should see the canvas and the 8 × 8 preview animate. This path needs no SDK, broker or LED Module. Press Ctrl+C to stop the server.

## Install for live control

In EmoraOS Dev Kit Manager, select the LED Module, verify a USB or wireless control connection, and apply **Full frames** at **25 or 50 Hz**. Export an **operator** application access JSON and set `FINNOX_APP_ACCESS` to its path. Set `FINNOX_LED_UID` to the selected LED Module’s full 24-character hexadecimal UID. Keep the access file outside this checkout.

Set `EMORAOS_MANAGER_SDK_WHEEL` to the full path of the paired `emoraos_manager-0.4.3-py3-none-any.whl`. The distribution is `emoraos-manager` and the Python import is `emoraos_manager`.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install "$EMORAOS_MANAGER_SDK_WHEEL" '.[test]'
python -c "from emoraos_manager import Client"
```

### Browser

Open **LED Studio** from **Examples** in EmoraOS Dev Kit Manager. To launch from a developer checkout, run the following command.

```sh
python launch.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --require-real --open-browser
```

The launcher prints a loopback URL. Click **Start output** and use **Turn off** when finished. Press Ctrl+C to stop the launcher. `--route usb|wireless` checks the current route. `--web-port 0` picks a free port. `--runtime 10..86400` sets an optional test limit in seconds.

Edit and preview the canvas before starting. The page waits for EmoraOS Dev Kit Manager to confirm the selected LED Module’s full-frame settings. Old links and saved output settings open the canvas. When the page asks for full-frame settings, apply them in EmoraOS Dev Kit Manager and then click **Start output**.

Click **Turn off** or close the controlling tab to release its writer. Switching tabs or opening another LED Studio tab leaves the writer with the original page. LED Studio releases its writer after eight seconds without a page heartbeat. Background timer throttling can reduce the rate of live drawing. The stream waits for a fresh canvas render and keeps its original creation time. If the original page is still playing when the wireless link briefly drops, it can resume after EmoraOS Dev Kit Manager confirms the same binding, the old output has stopped and the new settings are active. **Turn off** cancels the pending playback. Manager applies a separate deadline to checking the connection, verifying settings and resuming playback. When automatic recovery is unavailable, check the confirmed settings and click **Start output**.

LED Module choices show the first eight hexadecimal characters of the hardware UID and add two at a time when visible choices collide. Diagnostics shows the full selected UID and provides a copy action.

View the LED Module from its light-emitting face with the USB-C and button edge at the bottom. The drawing canvas and the matrix pointer use the SDK's same face layout. The canvas caption gives both axis directions. Each user coordinate ranges from 1 through 8.

On this face, (2,3) is cascade position 11. The native battery ring starts at (5,8), cascade position 40. (8,5) is cascade position 61.

### Python without a browser

For the shortest direct SDK example, use the operator access file and your LED Module’s full UID. The example imports `Client` from `emoraos_manager`, uses the active 25 or 50 Hz setting, sends full frames for one second and checks the original STOP result.

```sh
python examples/sdk_frame.py "$FINNOX_APP_ACCESS" "$FINNOX_LED_UID"
python examples/sdk_frame.py "$FINNOX_APP_ACCESS" "$FINNOX_LED_UID" --point 2 3
```

The point example uses `pixel_frame()` from the matching SDK to pack a user coordinate. The resulting 192 RGB888 bytes go straight to `control.frame()`.

For a long-running Python UI, see [the cancelable playback example](examples/sdk_frame_recovery.py). Run `play()` in one worker and set its stop event when the user stops playback or closes the UI. A renewal failure can open one replacement stream in the same process after the original STOP is confirmed and readback shows the same control scope is free. Check the reported original operation if STOP is still unconfirmed.

The viewer file is for discovery and read-only use. The SDK queue count reports MQTT submission. Check the LED Module for physical display. Use the versioned and matching SDK wheel from your kit provider. [Developer installation guide](https://developers.finnox.cn/docs/emoraos/install)

For an example using the application wrapper:

With the desired full-frame rate already applied in EmoraOS Dev Kit Manager, run the example for the current route. Omit `--route` to use the route that the service reports.

```sh
python examples/control_lamp.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --route usb
python examples/control_lamp.py --access "$FINNOX_APP_ACCESS" --uid "$FINNOX_LED_UID" --route wireless
```

Run one command at a time. The example queues a dim amber image for one second, prints the number of frames queued and releases its writer. Check the LED Module or its output evidence for physical output.

## Python API

Use `open_lamp(access_file, uid, route=...)` from `aibox_led.lighting`. Call `lamp.frame(rgb)` with 192 integer RGB channels (0–255) in row-major order from the top left. Apply brightness to the pixel values before submitting. The first valid frame starts the current stream. Pace later frames with `lamp.period_us`, expressed in microseconds. Use `lamp.off()` for an explicit Stop. Leaving the context releases its writer and closes the SDK connection.

For writer and receipt evidence, use `FinnoxProducer` from `aibox_led.lighting`. Read `snapshot()` for the selected instance, current settings revision and `features.canvas`. Start with `{"brightness": 128}` and pass its current instance and settings revision. Send frames using the stream ID returned by Start, a rising sequence, the original Unix-millisecond creation time and the RGB channels. The SDK frame TTL is 200 ms. Keep the writer ID returned by Start and pass it as `expected_writer_id` to `stop()`.

Check `FinnoxError.code` and `request_id` if available. When a write outcome is unknown, query the evidence for the original request before starting again.

## Source layout

| Path | Purpose |
| --- | --- |
| [`src/aibox_led/connection/`](src/aibox_led/connection/) | EmoraOS Dev Kit Manager Python SDK connection, device discovery, state reads and connection cleanup |
| [`src/aibox_led/lighting/`](src/aibox_led/lighting/) | Shared LED Module selection, lease, frame and off implementation |
| [`src/aibox_led/web/`](src/aibox_led/web/) and [`web/dist/`](web/dist/) | Loopback HTTP adapter and browser assets |
| [`src/aibox_led/diagnostics/`](src/aibox_led/diagnostics/) | Long-run client and evidence writer |
| [`examples/`](examples/) and [`tests/`](tests/) | Command-line LED Module example and Python/Chromium tests |

## Check frame delivery

Start LED Studio for the LED Module’s UID with the matching `--route`. Use `--check` for a read-only preflight. Choose the rate already active in EmoraOS Dev Kit Manager.

```sh
aibox-led-soak --uid "$FINNOX_LED_UID" --route wireless --fps 25 --seconds 30 --out ./evidence/frame-25
```

Use `--fps 50` with a matching 50 Hz configuration and `--seconds 1800` for a 30-minute capture.

During a wireless frame run, two unsent BUSY results for one periodic STATUS sample are logged as missing evidence. The next sample is due within one second. A second consecutive missed sample or a protection, identity or route failure ends the run and enters the normal Stop and release path. A run with a missed STATUS sample remains evidence-incomplete.

A compact frame-status response can omit control fields. For the same LED Module and stream, the soak tool rereads that status once. If the facts remain incomplete it reports `EVIDENCE_INCOMPLETE` and ends the run with the original writer’s guarded Stop. An explicitly changed writer, stream or output state reports `OUTPUT_INTERRUPTED`. Browser source sequence, SDK queue receipts and electrical output counters measure separate stages.

For the native RF backend, the soak tool records the original Stop and writer release separately from the matrix power rail, which STATUS does not verify.

### Desktop bundle

The EmoraOS Dev Kit Manager bundle stages LED Studio from the versioned `aibox_led_studio-*.whl` recorded in the release handoff. The wheel includes the launcher at `share/aibox-led-studio/launch.py`, the browser assets and the `aibox-led-soak` console command.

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

The repository tests use simulated LED Modules, a loopback server and controllable time. They cover preview, UI actions, launch lifetime, compatibility imports and asset lookup. A separate Finnox fixture can verify SDK connections, frame submission and writer cleanup. Actual USB/RF behavior, display output and performance require a physical test.

## Manager Demo releases

Build the wheel from the stable source tag. Use the issuer's Ed25519 key to package the same resources for the two Manager targets.

```sh
python tools/build_demo_release.py dist/aibox_led_studio-0.3.69-py3-none-any.whl demo-release --signing-key "$LED_STUDIO_DEMO_KEY"
```

The two `.emoraos-demo.zip` files belong beside `demo-release.json` and `demo-release.ed25519` on the versioned release. Use the platform's offline ZIP with Manager's local Demo import. Manager uses its bundled Python and SDK 0.4.3, the normal LED Studio launcher and the existing operator access checks. The issuer keeps the private key and supplies the public key for Manager's trusted publisher configuration.

## File versions

[`file_versions.json`](file_versions.json) lists the last release or independent revision with a substantive change to each Git-tracked file, including itself. Commentable files carry a matching `File version:` line near the top. JSON and license or third-party text use the manifest alone. Keep an unchanged file's version when releasing related files. For independent changes use a suffix such as `0.3.34-doc.1`.

When a file changes substantially, update its manifest entry and inline version if applicable. Add new paths and remove old ones as part of the same change, and update the manifest's own version for changes to the manifest. Stage the paths before running `python tools/check_file_versions.py`. It compares the manifest to `git ls-files` and checks the inline markers. Inspect a file's revision history with `git log --follow -- <path>`.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| The preview cannot open | Serve `web/dist` from the checkout and use the URL ending in `?preview=1`. |
| SDK install fails | Check the versioned `emoraos_manager-*.whl` filename, the supported version range and the current virtual environment. |
| No usable 2.4G Receiver detected | Reconnect the 2.4G Receiver, or switch to wired mode in EmoraOS Dev Kit Manager and connect the LED Module with a USB data cable. LED Studio clears the message when the control route is ready. Once the settings are verified, click **Start output**. |
| LED Module missing or output settings inactive | Check the full UID, operator access, active USB/RF route and applied settings in EmoraOS Dev Kit Manager. |
| Busy, stale instance or unknown result | Read the current writer and instance. Check the original result for uncertain writes. Start explicitly once the current route and settings are ready. |

If Finnox returns a compact device record without the LED Module’s control capabilities, LED Studio keeps the selected module visible while it reads the current device again. Output becomes available once the service confirms both the adapter and the current settings.

LED Studio reports the selected LED Module’s 2.4G Receiver and control route using the current device status from Finnox. The 2.4G Receiver can be ready while the LED Module’s control route or output settings are still being verified.

[MIT license](LICENSE) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [Google release preparation guide](https://opensource.google/documentation/reference/releasing/preparing) · [Google Python style guide](https://google.github.io/styleguide/pyguide.html)

### Returning to range and reconnecting USB

On loss of its private wireless link, the lamp turns off the matrix. Firmware supporting the standby ring starts white breathing only after ten continuous seconds of link loss on the lamp clock. The browser can still preview locally. Standby indication and thermal or power protections run on the lamp. USB re-enumeration follows a separate path.

Keep the original playing page open. Manager checks the lamp and boot, current route, independently confirmed shutdown, thermal permission, ownership and current settings. Wireless also checks the receiver, member slot, binding generation and new reservation. USB checks the new attachment of the same running lamp. After acquiring a fresh writer, Studio sends a newly rendered frame on a new stream. Stop, page closure, an explicit target change or a competing writer cancel resumption. Following a device reboot, wait for the current settings and start manually.
