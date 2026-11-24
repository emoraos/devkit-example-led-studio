# File version: 0.3.32
# SPDX-License-Identifier: MIT
"""Browser contract tests with synthetic devices and a local static server."""

from functools import partial
import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading

from playwright.sync_api import expect, sync_playwright
import pytest


DIST = Path(__file__).resolve().parents[1] / 'web/dist'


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


@pytest.mark.parametrize('mode', ['frame', 'effect'])
def test_mode_controls_and_receipts_keep_their_meaning_in_both_languages(page, mode):
    browser, url = page
    target = dict(id='example-lamp', instance_id='example-instance', name='Example Lamp', fixture=False,
                  led_profile={'effects':['solid', 'breath'], 'template_transition_max_ms':0},
                  led={'mode':mode, 'writer':None})
    settings = {'revision':'1','effective':{'mode':mode,'fps':25,'period_us':40_000,'reservation':None}}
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
    expect(browser.locator('#driver-mode')).to_have_text('Live frames' if mode=='frame' else 'On-device effects')
    expect(browser.locator('#driver-fps')).to_have_text('25 Hz')
    expect(browser.locator('#pulse-controls')).to_be_visible(visible=mode=='effect')
    expect(browser.locator('#comet-controls')).to_be_visible(visible=mode=='frame')
    expect(browser.locator('#effect-controls')).to_be_visible(visible=mode=='effect')
    if mode == 'effect':
        expect(browser.locator('#effect option[value="chase"]')).to_have_js_property('disabled', True)
        expect(browser.locator('#transition')).to_be_disabled()
    browser.locator('#start').click()
    expect(browser.locator('#notice')).to_contain_text('The lamp is busy.')
    expect(browser.locator('#notice')).not_to_contain_text('Opaque backend reason')
    browser.locator('#language').select_option('zh-CN')
    expect(browser.locator('#notice')).to_contain_text('灯板正忙')
    expect(browser.locator('#driver-mode')).to_have_text('逐帧画面' if mode=='frame' else '灯板灯效')
    expect(browser.locator('#driver-fps')).to_have_text('25 Hz')

    start_blocked = False
    browser.locator('#start').click()
    expect(browser.locator('#stop')).to_be_enabled()
    browser.locator('summary').click()
    expect(browser.locator('#driver-period')).to_have_text('40,000 µs')
    if mode == 'frame':
        expect(browser.locator('#output-state')).to_have_text('驱动已提交画面 · 当前输出待确认')
        expect(browser.locator('#output-proofs')).to_have_text('未知')
        browser.wait_for_function('window.ledStudio.producer.sequence > 0')
        assert any(operation=='frame' and len(body['rgb'])==192 for operation,body in calls)
    else:
        browser.locator('#pulse').click()
        expect(browser.locator('#notice')).to_have_text('已提交两次暗闪。')
        assert any(operation=='pulse' and body['period_ms']==500 and body['depth_percent']==50 for operation,body in calls)
    starts = sum(operation=='start' for operation,_ in calls)
    browser.locator('#language').select_option('en')
    assert sum(operation=='start' for operation,_ in calls)==starts
    expect(browser.locator('#stop')).to_be_enabled()
    browser.locator('#stop').click()
    expect(browser.locator('#shutdown-readback')).to_have_text('Output stopped · Control released')
    browser.locator('#language').select_option('zh-CN')
    expect(browser.locator('#shutdown-receipt')).to_have_text('已执行（设备原号 12）')
