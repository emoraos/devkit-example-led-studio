# File version: 0.3.64
# SPDX-License-Identifier: MIT
"""Browser contract tests with synthetic devices and a local static server."""

from functools import partial
import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

from playwright.sync_api import expect, sync_playwright
import pytest


DIST = Path(os.getenv('STUDIO_TEST_DIST', Path(__file__).resolve().parents[1] / 'web/dist'))


@pytest.fixture
def page():
    handler = partial(SimpleHTTPRequestHandler, directory=str(DIST))
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with sync_playwright() as play:
                browser = play.chromium.launch(executable_path=os.getenv('STUDIO_TEST_CHROMIUM'))
                try:
                    yield browser.new_page(locale='en-US'), f'http://127.0.0.1:{server.server_port}'
                finally:
                    browser.close()
        finally:
            server.shutdown()
            thread.join()


def test_offline_preview_without_device_api(page):
    browser, url = page
    browser.set_viewport_size({'width': 390, 'height': 844})
    api_requests = []
    browser.on('request', lambda request: api_requests.append(request.url) if '/api/' in request.url else None)
    browser.goto(url+'/?preview=1')
    expect(browser.locator('#broker-badge')).to_have_text('Offline preview')
    expect(browser.locator('#start')).to_be_hidden()
    browser.locator('#orbit').check()
    browser.wait_for_function('window.ledStudio.frame.some(channel => channel > 0)')
    browser.locator('#language').select_option('zh-CN')
    expect(browser.locator('html')).to_have_attribute('lang', 'zh-CN')
    expect(browser.locator('#broker-badge')).to_have_text('离线预览')
    assert not api_requests
    assert browser.evaluate('document.documentElement.scrollWidth === innerWidth')


def test_frame_controls_and_receipts_keep_their_meaning_in_both_languages(page):
    mode = 'frame'
    browser, url = page
    target = dict(id='example-lamp', instance_id='example-instance', name='Example Lamp', fixture=False,
                  led_profile={'modes':['frame'], 'frame_available':True},
                  led={'mode':mode, 'writer':None})
    fps = 25 if mode == 'frame' else 5
    settings = {'revision':'1','effective':{'mode':mode,'fps':fps,'period_us':1_000_000 // fps,'reservation':None}}
    state = dict(schema='finnox.led.producer/1', service=dict(connected=True, online=True, service_instance='example-service'),
                 ready=True, active=False, selected=target, driver_settings=settings, active_control_api=True,
                 devices=[target], features=dict(canvas=mode=='frame', effect=mode=='effect', pulse=mode=='effect'))
    calls = []
    start_blocked = True

    def endpoint(route):
        operation = route.request.url.split('/')[-1]
        body = route.request.post_data_json if route.request.method == 'POST' else None
        calls.append((operation, body))
        if operation == 'start':
            if start_blocked:
                route.fulfill(status=409, json={'error':{'code':'LED_DEVICE_BUSY','message':'Opaque backend reason'}})
                return
            target['led'] = dict(mode=mode, stream_id='example-stream', writer={'writer_id':'example-writer'},
                                 counters=dict(accepted='99', driver_submitted='99', physical_output='0'),
                                 startup_phase='waiting_for_first_frame' if mode=='frame' else None)
            state.update(active=True, claimed=True, writer_id='example-writer', settings=body['settings'])
        elif operation == 'stop':
            target['led']['writer'] = None
            state.update(active=False, claimed=False, writer_id=None, last_release=dict(
                release=dict(status='APPLIED', device_applied=True, response={'result':dict(
                    output_stopped=True, original_operation={'operation':'12'})}),
                writer_readback={'writer_id':None}))
        route.fulfill(json=state if operation!='frame' else {'accepted':True})

    browser.route('**/api/**', endpoint)
    browser.goto(url)
    expect(browser.locator('#driver-mode')).to_have_text('Live frames')
    expect(browser.locator('#driver-fps')).to_have_text('25 Hz')
    expect(browser.locator('#driver-rate-label')).to_have_text('Frame rate')
    expect(browser.locator('#pulse-controls')).to_have_count(0)
    expect(browser.locator('#effect-controls')).to_have_count(0)
    expect(browser.locator('#comet-controls')).to_be_visible()
    browser.locator('#start').click()
    expect(browser.locator('#notice')).to_contain_text('The LED Module is busy.')
    expect(browser.locator('#notice')).not_to_contain_text('Opaque backend reason')
    browser.locator('#language').select_option('zh-CN')
    expect(browser.locator('#notice')).to_contain_text('LED Module 正忙')
    expect(browser.locator('#driver-mode')).to_have_text('逐帧画面')
    expect(browser.locator('#driver-fps')).to_have_text('25 Hz')

    expect(browser.locator('#driver-rate-label')).to_have_text('帧率')
    start_blocked = False
    browser.locator('#start').click()
    expect(browser.locator('#stop')).to_be_enabled()
    browser.locator('summary').click()
    expect(browser.locator('#driver-period')).to_have_text('40,000 µs')
    expect(browser.locator('#output-state')).to_have_text('驱动已提交画面 · 当前输出待确认')
    expect(browser.locator('#output-proofs')).to_have_text('未知')
    browser.wait_for_function('window.ledStudio.producer.sequence > 0')
    assert any(operation=='frame' and len(body['rgb'])==192 for operation,body in calls)
    starts = sum(operation=='start' for operation,_ in calls)
    browser.locator('#language').select_option('en')
    assert sum(operation=='start' for operation,_ in calls)==starts
    expect(browser.locator('#stop')).to_be_enabled()
    browser.locator('#stop').click()
    expect(browser.locator('#shutdown-readback')).to_have_text('Output stopped · Control released')
    browser.locator('#language').select_option('zh-CN')
    expect(browser.locator('#shutdown-receipt')).to_have_text('已执行（设备原号 12）')


def frame_browser_state(fps=25):
    target = dict(id='test-lamp', uid='1' * 24, instance_id='first-route', fixture=False,
                  connection={'state':'connected'}, network={'access':{'current_control_path':'usb','mode':'wired','business_ready':True}},
                  led_profile={'modes':['frame'], 'frame_available':True},
                  led={'mode':'frame', 'writer':None})
    return dict(schema='finnox.led.producer/1',
                service=dict(connected=True, online=True, service_instance='test-service'),
                ready=True, selected=target, devices=[target], active=False, active_control_api=True,
                driver_settings=dict(state='active', instance_id=target['instance_id'], revision='1',
                    effective=dict(mode='frame', fps=fps, period_us=1_000_000//fps)),
                driver_settings_state='active', features=dict(canvas=True))


@pytest.mark.parametrize('path', ['usb', 'wireless'])
def test_legacy_selection_shows_frames_and_preserves_original_stop(page, path):
    browser, url = page
    state = frame_browser_state()
    target = state['selected']
    target['network']['access'].update(current_control_path=path, mode='wired' if path=='usb' else 'wireless')
    state['driver_settings']['effective'].update(mode='effect',fps=5,period_us=200000)
    state['features'] = dict(canvas=False,effect=True,pulse=True)
    target['led']['writer'] = {'writer_id':'original'}
    state.update(active=True, claimed=True, writer_id='original')
    writes = []

    def endpoint(route):
        operation = route.request.url.rsplit('/', 1)[-1]
        if operation in ('stop', 'start', 'update', 'pulse', 'frame'):
            writes.append((operation, route.request.post_data_json))
        if operation == 'stop':
            target['led']['writer'] = None
            state.update(active=False, claimed=False, writer_id=None)
        if operation == 'start':
            target['led']['writer'] = {'writer_id':'frame-owner'}
            state.update(active=True, claimed=True, writer_id='frame-owner')
        route.fulfill(json=state if operation!='frame' else {'accepted':True})

    browser.route('**/api/**', endpoint)
    browser.goto(url+'/?mode=effect&fps=5')
    expect(browser.locator('#mode-note')).to_contain_text('Apply full-frame settings at 25 or 50 Hz')
    expect(browser.locator('#effect-controls')).to_have_count(0)
    expect(browser.locator('#pulse-controls')).to_have_count(0)
    expect(browser.locator('#comet-controls')).to_be_visible()
    expect(browser.locator('#start')).to_be_disabled()
    assert writes == []
    browser.locator('#stop').click()
    expect(browser.locator('#stop')).to_be_disabled()
    assert writes == [('stop', {'instance_id':'first-route','expected_writer_id':'original'})]
    state['features'] = dict(canvas=True,effect=False,pulse=False)
    state['driver_settings']['effective'].update(mode='frame',fps=25,period_us=40000)
    expect(browser.locator('#start')).to_be_enabled()
    assert len(writes) == 1
    browser.locator('#start').click()
    expect(browser.locator('#stop')).to_be_enabled()
    assert [body for operation, body in writes if operation == 'start'][0]['settings'] == {'brightness':128}


def test_hidden_tab_keeps_its_writer_and_heartbeat(page):
    browser, url = page
    state = frame_browser_state()
    requests = []

    def endpoint(route):
        operation = route.request.url.rsplit('/', 1)[-1]
        owner = route.request.headers.get('x-studio-page')
        if operation == 'start':
            state.update(active=True, claimed=True, writer_id='w', browser_page=owner)
            state['selected']['led']['writer'] = {'writer_id':'w'}
        requests.append((operation, owner))
        route.fulfill(json=state)

    browser.route('**/api/**', endpoint)
    browser.goto(url)
    browser.locator('#start').click()
    expect(browser.locator('#stop')).to_be_enabled()
    requests.clear()
    with browser.expect_request(lambda request: request.url.endswith('/api/status')
                                and request.headers.get('x-studio-page') == state['browser_page']):
        browser.evaluate("""() => {
          Object.defineProperty(document, 'hidden', {configurable:true, value:true});
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
    expect(browser.locator('#stop')).to_be_enabled()
    assert not any(operation == 'stop' for operation, _ in requests)


def test_distinguishes_local_http_service_and_lamp_revalidation(page):
    browser, url = page
    state = frame_browser_state()
    fault = None
    writes = []

    def endpoint(route):
        path = route.request.url.rsplit('/', 1)[-1]
        if path == 'status' and fault == 'network':
            route.abort()
        elif path == 'status' and fault == 'response':
            route.fulfill(status=503, content_type='text/html', body='Service unavailable')
        elif path == 'status' and fault == 'typed':
            route.fulfill(status=409, json={'error':{'code':'LED_SETTINGS_RF_NOT_READY'}})
        else:
            if path != 'catalog' and route.request.method == 'POST':
                writes.append(path)
            route.fulfill(json=state)

    browser.route('**/api/**', endpoint)
    browser.goto(url)
    expect(browser.locator('#start')).to_be_enabled()
    fault = 'network'
    expect(browser.locator('#notice')).to_contain_text('Cannot reach the local LED Studio service')
    expect(browser.locator('#start')).to_be_disabled()
    expect(browser.locator('#comet-controls')).to_be_visible()
    fault = 'response'
    expect(browser.locator('#notice')).to_contain_text('local LED Studio service returned an invalid response')
    fault = 'typed'
    expect(browser.locator('#notice')).to_contain_text('LED_SETTINGS_RF_NOT_READY')
    assert 'local LED Studio service' not in browser.locator('#notice').inner_text()
    state.update(service=dict(connected=False, online=False, service_instance='test-service'),
                 ready=False, driver_settings=None, driver_settings_state=None)
    fault = None
    expect(browser.locator('#mode-note')).to_have_text('LED Studio is running. Waiting for Finnox.')
    expect(browser.locator('#notice')).to_have_text('')

    state.update(service=dict(connected=True, online=True, service_instance='test-service'),
                 ready=False, reattaching_uid=state['selected']['uid'])
    expect(browser.locator('#mode-note')).to_have_text('Waiting for the same LED Module')
    state['selected']['instance_id'] = 'verified-second-route'
    state.update(ready=True, driver_settings_state='requires_validation')
    expect(browser.locator('#mode-note')).to_have_text('Finnox is verifying the LED Module’s saved output settings.')
    expect(browser.locator('#start')).to_be_disabled()
    expect(browser.locator('#comet-controls')).to_be_visible()
    state['driver_settings_state'] = 'unconfigured'
    expect(browser.locator('#mode-note')).to_have_text('Apply output settings in EmoraOS Dev Kit Manager.')
    state['driver_settings_state'] = 'unavailable'
    expect(browser.locator('#mode-note')).to_have_text('Output settings are unavailable for the current connection.')

    state.update(driver_settings=frame_browser_state()['driver_settings'], driver_settings_state='active')
    state['driver_settings']['instance_id'] = 'verified-second-route'
    expect(browser.locator('#start')).to_be_enabled()
    expect(browser.locator('#notice')).to_have_text('LED Module reconnected. You can start output.')
    expect(browser.locator('#comet-controls')).to_be_visible()
    assert not writes


@pytest.mark.parametrize('path', ['wireless', 'usb'])
def test_wireless_route_help_clears_on_verified_recovery(page, path):
    browser, url = page
    state = frame_browser_state()
    target = state['selected']
    target['studio_output_route_blocker'] = 'receiver_unavailable'
    target['network']['access']['current_control_path'] = 'none'
    driver = state['driver_settings']
    state.update(ready=False, driver_settings=None, driver_settings_state=None)
    writes = []

    def endpoint(route):
        operation = route.request.url.rsplit('/', 1)[-1]
        if operation not in ('catalog', 'status'):
            writes.append(operation)
        route.fulfill(json=state)

    browser.route('**/api/**', endpoint)
    browser.goto(url)
    button = browser.locator('#start')
    note = browser.locator('#mode-note')
    assert browser.title() == "LED Studio"
    expect(browser.locator('[data-i18n="lamp"]')).to_have_text("LED Module")
    expect(browser.locator('[data-i18n="receiver"]')).to_have_text("2.4G Receiver")
    expect(button).to_be_disabled()
    expect(button).to_have_attribute('aria-describedby', 'mode-note')
    expect(note).to_contain_text('No usable 2.4G Receiver was detected.')
    browser.locator('#language').select_option('zh-CN')
    expect(browser.locator('[data-i18n="lamp"]')).to_have_text("LED Module")
    expect(browser.locator('[data-i18n="receiver"]')).to_have_text("2.4G 接收机")
    expect(note).to_have_text(
        'LED Module 当前为无线模式，未检测到可用的 2.4G 接收机。请在 EmoraOS Dev Kit Manager 切换为有线模式，并通过 USB 连接 LED Module。')
    browser.locator('#language').select_option('en')

    if path == 'wireless':
        target['studio_output_route_blocker'] = 'receiver_reconnecting'
        expect(note).to_contain_text('2.4G Receiver is reconnecting')
        target['studio_output_route_blocker'] = 'different_network'
        expect(note).to_contain_text('belongs to a different wireless network')
    state['service']['online'] = False
    expect(note).to_have_text('LED Studio is running. Waiting for Finnox.')
    state['service']['online'] = True
    del target['studio_output_route_blocker']
    expect(note).to_contain_text('control connection is not ready')
    expect(button).to_be_disabled()

    target['network']['access'].update(current_control_path=path, mode='wireless' if path=='wireless' else 'wired')
    state.update(ready=True, driver_settings_state='requires_validation')
    expect(note).to_have_text('Finnox is verifying the LED Module’s saved output settings.')
    expect(button).to_be_disabled()
    state.update(driver_settings=driver, driver_settings_state='active')
    expect(button).to_be_enabled()
    expect(note).not_to_contain_text('receiver')
    assert not writes


def test_uid_summaries_disambiguate_but_selection_and_copy_keep_full_ids(page):
    browser, url = page
    state = frame_browser_state()
    first = state["selected"]
    first.update(uid="A0B1C2D3AB00112233E339E3", name="LED Module E339E3")
    second = dict(first, id="wireless_A0B1C2D3ca00112233e339e3", uid="a0b1c2d3ca00112233e339e3",
                  local_alias="Lab B", instance_id="second-route")
    third = dict(first, id="wireless_FEDCBA987654321001E339E3", uid="FEDCBA987654321001E339E3",
                 name="LED Module FEDCBA98", instance_id="third-route")
    receiver_uid = "654321fe7856341201e339e3"
    first["network"] = {
        "access": {"current_control_path": "wireless", "mode": "wireless", "mode_saved": True,
                   "business_ready": True, "wireless_receiver": {"device_id": "host-binding", "state": "ready"}},
        "membership": {"host_device_id": "host-binding", "host_uid": receiver_uid},
    }
    state["devices"] = [first, second, third]
    selections = []
    def endpoint(route):
        if route.request.url.endswith("/api/select"):
            key = route.request.post_data_json["device_id"]
            selections.append(key)
            current = next(d for d in state["devices"] if d["id"] == key)
            state["selected"] = current
            state["driver_settings"]["instance_id"] = current["instance_id"]
        route.fulfill(json=state)
    browser.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
    browser.route("**/api/**", endpoint)
    browser.goto(url)
    catalog = browser.locator("#light option")
    expect(catalog).to_have_text(["Select an LED Module", "LED Module · A0B1C2D3AB", "Lab B · A0B1C2D3CA",
                                  "LED Module · FEDCBA98"], timeout=2000)
    browser.get_by_text("Diagnostics", exact=True).click()
    expect(browser.locator("#module-uid")).to_have_text(first["uid"])
    expect(browser.locator("#mcu-frames")).to_have_text("654321FE")
    browser.locator("#copy-receiver-uid").click()
    assert browser.evaluate("navigator.clipboard.readText()") == receiver_uid
    browser.locator("#light").select_option(second["id"])
    expect(browser.locator("#module-uid")).to_have_text(second["uid"])
    browser.locator("#copy-module-uid").click()
    assert browser.evaluate("navigator.clipboard.readText()") == second["uid"]
    assert selections == [second["id"]]
    # A newly visible peer that differs from the first by its last byte
    # requires the full prefix, while other UIDs keep their shorter length.
    last = dict(first, id="last-byte", uid="A0B1C2D3AB00112233E339E4", name="LED Module E339E4")
    state["devices"].append(last)
    expect(catalog).to_have_text(["Select an LED Module", "LED Module · A0B1C2D3AB00112233E339E3",
                                  "Lab B · A0B1C2D3CA", "LED Module · FEDCBA98",
                                  "LED Module · A0B1C2D3AB00112233E339E4"])
    browser.locator("#light").select_option(first["id"])
    expect(browser.locator("#mcu-frames")).to_have_text("654321FE")
    first["network"]["access"]["wireless_receiver"]["device_id"] = "receiver_E339E3"
    expect(browser.locator("#mcu-frames")).to_have_text("—")
    expect(browser.locator("#copy-receiver-uid")).to_be_hidden()


def test_sender_waits_for_fresh_canvas_after_render_stall(page):
    browser, url = page
    state = frame_browser_state()
    target = state["selected"]
    frames = []
    browser.add_init_script("""(() => {
      const raf=window.requestAnimationFrame.bind(window);
      let paused=false, held=null;
      window.pauseLedPaint=()=>{paused=true; return Date.now();};
      window.continueLedPaint=()=>{
        paused=false;
        if(held){ const draw=held; held=null; raf(draw); }
        return Date.now();
      };
      window.requestAnimationFrame=callback=>{
        if(callback.name !== 'draw') return raf(callback);
        return raf(ts=>{ if(paused) held=callback; else callback(ts); });
      };
    })()""")

    def endpoint(request):
        operation = request.request.url.rsplit("/", 1)[-1]
        if operation == "start":
            owner = request.request.headers.get("x-studio-page")
            state.update(active=True, claimed=True, writer_id="writer", browser_page=owner)
            target["led"].update(writer={"writer_id": "writer"}, stream_id="stream")
        elif operation == "frame":
            frames.append(request.request.post_data_json)
            request.fulfill(json={"accepted": True})
            return
        elif operation == "stop":
            state.update(active=False, claimed=False, writer_id=None, browser_page=None)
            target["led"].update(writer=None, stream_id=None)
        request.fulfill(json=state)

    browser.route("**/api/**", endpoint)
    browser.goto(url)
    browser.locator("#orbit").check()
    browser.locator("#start").click()
    expect(browser.locator("#stop")).to_be_enabled()
    browser.wait_for_function("() => window.ledStudio.producer.sequence >= 5")
    paused = browser.evaluate("window.pauseLedPaint()")
    browser.wait_for_timeout(160)
    count_at_stall = len(frames)
    browser.wait_for_timeout(450)
    assert count_at_stall >= 5 and len(frames) == count_at_stall
    assert all(int(f["created_at_unix_ms"]) <= paused for f in frames)
    assert browser.evaluate("window.ledStudio.producer.writerId") == "writer"
    resumed = browser.evaluate("window.continueLedPaint()")
    browser.wait_for_function("(count) => window.ledStudio.producer.sequence >= count + 3", arg=count_at_stall)
    browser.wait_for_timeout(120)
    new = frames[count_at_stall:]
    assert len(new) >= 3
    assert all(int(f["created_at_unix_ms"]) >= resumed for f in new)
    assert {f["stream_id"] for f in new}=={"stream"}
    assert len({f["created_at_unix_ms"] for f in frames})==len(frames)
    browser.locator("#stop").click()
    expect(browser.locator("#stop")).to_be_disabled()
