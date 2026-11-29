#!/usr/bin/env python3
# File version: 0.3.58
# SPDX-License-Identifier: MIT
"""Run LED Studio and connect to the Finnox device service over public MQTT."""
import argparse
import os
import re
from pathlib import Path
import signal
import sys
import time
import webbrowser

PROJECT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT / 'src'))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--access', type=Path, default=os.environ.get('FINNOX_APP_ACCESS'),
                   help='Operator app-access.json exported by EmoraOS Dev Kit Manager (or FINNOX_APP_ACCESS)')
    target = p.add_mutually_exclusive_group()
    target.add_argument('--device', help='Full device_id from the Finnox inventory; otherwise choose in the page')
    target.add_argument('--uid', help='Complete 24-hex hardware UID; resolve the device_id from Finnox inventory')
    p.add_argument('--route', choices=('usb', 'wireless'), help='Require this current LED control route without changing it')
    p.add_argument('--require-real', action='store_true', help='Require a physical LED Module; an explicit --route also requires live control at launch')
    p.add_argument('--allow-fixture', action='store_true', help='Explicit software testing only; permit Finnox fixture devices')
    p.add_argument('--web-port', type=int, default=8080)
    p.add_argument('--runtime', type=int, help='Optional test time limit, 10..86400 seconds')
    p.add_argument('--open-browser', action='store_true')
    args = p.parse_args()
    if args.access is None:
        p.error('请用 --access 指定从 EmoraOS Dev Kit Manager 导出的 app-access.json')
    if args.uid and not re.fullmatch(r'[0-9a-fA-F]{24}', args.uid):
        p.error('--uid 需要完整24位十六进制硬件标识')
    if args.require_real and not (args.device or args.uid):
        p.error('--require-real 需要明确 --uid 或 --device，请指定 LED Module')
    if args.require_real and args.allow_fixture:
        p.error('--require-real 与 --allow-fixture 不能同时使用')
    if args.runtime is not None and not 10 <= args.runtime <= 86400:
        p.error('--runtime 需要10..86400秒')
    if not 0 <= args.web_port <= 65535:
        p.error('--web-port 需要0..65535')
    try:
        from aibox_led import SDK_DISTRIBUTION, SDK_PRODUCT_NAME, SDK_REQUIREMENT
        from aibox_led.connection import FinnoxClient, FinnoxError
        from aibox_led.lighting import FinnoxProducer
        from web_server import server
    except ModuleNotFoundError as error:
        if error.name != 'emoraos_manager':
            raise
        print(f'LED Studio 缺少 {SDK_PRODUCT_NAME}。请从开发者包安装 {SDK_DISTRIBUTION}{SDK_REQUIREMENT}。',
              file=sys.stderr)
        return 1
    running = True
    def stop(*_):
        nonlocal running
        running = False
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop)
    client = producer = None
    try:
        client = FinnoxClient(args.access, allow_fixture=args.allow_fixture)
        producer = FinnoxProducer(client, args.device, uid=args.uid, route=args.route,
                                  require_real=args.require_real, allow_waiting_route=True)
        with server(producer, args.web_port) as http:
            url = f'http://127.0.0.1:{http.server_port}'
            print(f'LED Studio：{url}', flush=True)
            print(f'Finnox gateway：{client.gateway_id}；按 Ctrl+C 退出生产者', flush=True)
            if args.open_browser:
                webbrowser.open(url)
            deadline = None if args.runtime is None else time.monotonic() + args.runtime
            while running and (deadline is None or time.monotonic() < deadline):
                http.handle_request()
    except (FinnoxError, OSError, ValueError) as error:
        code = f' [{error.code}]' if isinstance(error, FinnoxError) else ''
        print(f'LED Studio{code} {error}', file=sys.stderr)
        return 1
    finally:
        if producer:
            producer.close()
        elif client:
            client.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
