# File version: 0.3.65
# SPDX-License-Identifier: MIT
"""Bounded, opt-in LED playback recovery in a single SDK client."""

import argparse
import json
import math
import signal
import time
from threading import Event

from emoraos_manager import Client, FinnoxError


def describe(error, result=None):
    cause = error.__cause__ if isinstance(error.__cause__, FinnoxError) else error
    result = result or cause.result
    body = (result.raw.get("result") or {}) if result else {}
    return dict(code=error.code, cause=cause.code, request_id=result.request_id if result else cause.request_id,
                status=result.status if result else None, command_id=result.command_id if result else None,
                operation=(body.get("original_operation") or {}).get("operation"))


def scope(client, led, settings):
    record = led.info.raw
    network = record.get("network") or {}
    access = network.get("access") or {}
    route = settings.get("scope", {}).get("transport")
    if (settings.get("state") != "active" or route not in {"usb", "wireless"}
            or settings["scope"].get("device_uid") != led.info.uid
            or access.get("current_control_path") != route or access.get("business_ready") is not True
            or access.get("control_block_reason") is not None):
        raise FinnoxError("LED_SETTINGS_NOT_ACTIVE", "请在 Manager 确认当前控制路径和画面设置。")
    binding = None
    if route == "wireless":
        member = network.get("membership") or {}
        binding = tuple(member.get(key) for key in ("host_uid", "network_id", "slot", "binding_generation"))
        if member.get("state") != "joined" or None in binding:
            raise FinnoxError("LED_BINDING_UNCONFIRMED", "请在 Manager 确认无线归属。")
    connection = client.connection
    return (connection.generation, connection.service_instance, led.info.id, led.info.instance_id,
            route, settings["effective"]["fps"], binding)


def read_ready(client, uid):
    led = client.led(uid, timeout=.6)
    settings = led.read_settings(timeout=.6)
    state = led.info.raw.get("led") or {}
    if "writer" not in state:
        raise FinnoxError("LED_WRITER_UNCONFIRMED", "等待当前控制持有人状态。")
    if state["writer"] is not None:
        raise FinnoxError("LED_WRITER_BUSY", "已有其他会话控制 LED Module。")
    template = state.get("template") or {}
    if (template.get("output_mutation_blocked") is True
            or (template.get("stop_confirmation") or {}).get("state") == "pending"):
        raise FinnoxError("LED_ORIGINAL_RESULT_PENDING", "等待上一会话关断确认。")
    return led, scope(client, led, settings)


def check_original(error, notify):
    result = error.result
    # An incomplete reply can hide an executed command. Use only the original number.
    if result and (result.unknown or error.code == "RESULT_TOO_LARGE"):
        try:
            return result.query(refresh=False, timeout=.6)
        except FinnoxError as query_error:
            notify("original_readback_failed", describe(query_error))
    return result


def release_once(control, original_scope, notify):
    try:
        result = control.release()
    except FinnoxError as error:
        result = check_original(error, notify)
        notify("stop_response", describe(error, result))
    body = (result.raw.get("result") or {}) if result else {}
    stopped = bool(result and result.applied and result.command_id
                   and result.service_instance == original_scope[1]
                   and (body.get("device_id"), body.get("instance_id")) == original_scope[2:4]
                   and body.get("kind") == "release" and body.get("output_stopped") is True)
    notify("stop_confirmed" if stopped else "stop_unconfirmed",
           dict(request_id=result.request_id if result else None, command_id=result.command_id if result else None,
                operation=(body.get("original_operation") or {}).get("operation")))
    return stopped


def recover_ready(client, uid, original_scope, stop, deadline, notify):
    # Short, cancelable read-only backoff. Stop immediately on identity/owner conflict.
    for delay in (.15, .30, .60):
        if time.monotonic() + delay + 1.2 >= deadline or stop.wait(delay):
            return None
        try:
            led, current_scope = read_ready(client, uid)
        except FinnoxError as error:
            notify("recovery_read", describe(error))
            if error.code not in {"RESULT_TOO_LARGE", "RESPONSE_TIMEOUT", "SERVICE_OFFLINE",
                                  "DEVICE_NOT_FOUND", "LED_SETTINGS_NOT_ACTIVE", "LED_WRITER_UNCONFIRMED"}:
                return None
            continue
        if current_scope != original_scope:
            notify("recovery_scope_changed", {})
            return None
        return led
    return None


def play(client, uid, stop, render, notify, *, seconds=12, lease_ms=5000):
    """Run one explicit intent. Allow at most one replacement after an applied original STOP."""
    if stop.is_set():
        return "stopped"
    if client.connection.scope != "operator":
        raise FinnoxError("READ_ONLY_ACCESS", "请使用 operator 访问文件。")
    deadline = time.monotonic() + seconds
    led, original_scope = read_ready(client, uid)
    route, fps = original_scope[4:6]
    for attempt in range(2):
        if led is None or stop.is_set() or time.monotonic() >= deadline:
            return "stopped" if stop.is_set() else "needs_start"
        context = led.control(mode="frame", fps=fps, route=route, lease_ms=lease_ms)
        if stop.is_set() or time.monotonic() >= deadline:
            return "stopped" if stop.is_set() else "needs_start"
        failure = None
        # Enter failure uses the SDK's startup cleanup. In particular, an unknown
        # acquire/START never enters the application's retry loop.
        with context as control:
            try:
                origin, slot = time.monotonic(), 0
                notify("stream_started", {"attempt": attempt + 1})
                while not stop.is_set() and time.monotonic() < deadline:
                    if control.error:
                        raise control.error
                    now = time.monotonic()
                    if stop.wait(max(0, min(origin + slot / fps, deadline) - now)):
                        break
                    now = time.monotonic()
                    if now >= deadline:
                        break
                    slot = max(slot, int((now - origin) * fps)) + 1
                    frame = render()
                    created_ms = time.time_ns() // 1_000_000
                    if not stop.is_set():
                        control.frame(frame, created_at_unix_ms=created_ms)
            except FinnoxError as error:
                failure = error
                notify("stream_ended", describe(error))
            finally:
                stopped = release_once(control, original_scope, notify)
        if not stopped:
            return "stop_unconfirmed"
        if stop.is_set() or failure is None:
            return "stopped"
        cause = failure.__cause__
        # A known negative renewal can recover only after proof above. An unknown
        # write, oversized response, changed route or disconnect needs a new user Start.
        if (attempt or failure.code not in {"RENEW_FAILED", "LEASE_EXPIRED"}
                or not isinstance(cause, FinnoxError) or cause.result is None
                or cause.result.status not in {"REJECTED", "NOT_EXECUTED"}
                or cause.code not in {"LED_LEASE_BUSY", "STALE_WRITER"}):
            return "needs_start"
        led = recover_ready(client, uid, original_scope, stop, min(deadline, time.monotonic() + 4), notify)
    return "needs_start"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("access", help="Operator app-access.json from EmoraOS Dev Kit Manager")
    parser.add_argument("uid", help="Full hardware UID")
    parser.add_argument("--seconds", type=float, default=12)
    args = parser.parse_args()
    if not math.isfinite(args.seconds) or args.seconds <= 0:
        parser.error("--seconds must be positive and finite")
    stop = Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())

    def notify(event, fields):
        print(json.dumps(dict(event=event, **fields), ensure_ascii=False), flush=True)

    try:
        with Client(args.access) as client:
            try:
                outcome = play(client, args.uid, stop, lambda: bytes((12, 4, 0)) * 64, notify, seconds=args.seconds)
            except FinnoxError as error:
                notify("start_or_read_failed", describe(error))
                if error.release_result:
                    notify("startup_cleanup", describe(error, error.release_result))
                if error.result is not None and (error.result.unknown or error.code == "RESULT_TOO_LARGE"):
                    notify("original_readback", describe(error, check_original(error, notify)))
                return 1
    except FinnoxError as error:
        notify("connection_failed", describe(error))
        return 1
    notify(outcome, {})
    return {"stopped": 0, "needs_start": 1, "stop_unconfirmed": 2}[outcome]


if __name__ == "__main__":
    raise SystemExit(main())
