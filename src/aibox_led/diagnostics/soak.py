# File version: 0.3.58
# SPDX-License-Identifier: MIT
"""Measure one real-hardware LED Studio frame stream through the browser's local API."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlencode

from .. import (FRAME_ONLY_CODE, FRAME_ONLY_MESSAGE, FRAME_RATES, SDK_DISTRIBUTION, SDK_PRODUCT_NAME,
                SDK_REQUIREMENT, sdk_supports)
from .evidence import SoakEvidence, begin_cleanup, catch_termination, json_line


CASE_SECONDS = 1800
SAMPLE_NS = 10_000_000_000
MISSED_STATUS_RECHECK_NS = 1_000_000_000
FRAME_STATE_RECHECK_SECONDS = 1.05  # Studio normally refreshes device state once per second.
WIRELESS_STATUS_UNSENT = 0x554E5301
FRAME_COUNTERS = ("accepted", "replaced", "expired", "rejected", "transport_submitted",
                  "driver_submitted", "slave_mcu_admitted", "slave_mcu_admitted_lower_bound",
                  "slave_mcu_unconfirmed", "slave_display_replaced", "device_applied", "physical_output")
OUTPUT_SCOPE = "successful_hardware_output_including_black_and_probe"


class RunError(RuntimeError):
    def __init__(self, message, detail=None):
        super().__init__(message)
        self.detail = detail


class FrameStateUnconfirmed(RunError):
    """The current snapshot omits a fact required to prove an active frame stream."""


class Studio:
    def __init__(self, port):
        self.port = port

    def call(self, operation, body=None):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=12)
        method = "GET" if body is None else "POST"
        try:
            connection.request(method, f"/api/{operation}",
                               None if body is None else json.dumps(body, separators=(",", ":")),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            value = json.load(response)
        except (OSError, HTTPException, ValueError) as error:
            raise RunError(f"{operation}: STUDIO_UNREACHABLE_OR_INVALID ({error})") from None
        finally:
            connection.close()
        if not isinstance(value, dict):
            raise RunError(f"{operation}: INVALID_STUDIO_RESPONSE")
        if response.status != 200:
            error = value.get("error", {})
            raise RunError(f"{operation}: {error.get('code', response.status)} {error.get('message', '')}", error)
        return value


def write_line(file, value):
    file.write(json_line(value))


def state_identity(state):
    device = state.get("selected") or {}
    return (state.get("service", {}).get("service_instance"), device.get("instance_id"))


def reported_power_on(state, value):
    native = ((state.get("selected") or {}).get("led") or {}).get("native") or {}
    # RF47 STATUS112 byte 50 is reserved on the released board. The host's
    # compatibility projection cannot prove that the rail was turned off.
    if native.get("backend") == "rf_native_owner":
        return None
    return value if type(value) is bool else None


def led_state(state):
    led = (state.get("selected") or {}).get("led") or {}
    return led.get("template") or led


def check_target(state, args, identity=None):
    target = state.get("selected") or {}
    profile = target.get("led_profile") or {}
    access = (target.get("network") or {}).get("access") or {}
    if (state.get("require_real") is not True or target.get("fixture") is not False
            or str(target.get("uid", "")).upper() != args.uid):
        raise RunError("REAL_DEVICE_REQUIRED: LED Studio 未锁定指定的真实 LED Module UID")
    if (not state.get("ready") or profile.get("id") != "finnox.led/1"
            or profile.get("available") is not True or profile.get("live_adapter") is not True):
        raise RunError("LED_LIVE_ADAPTER_UNAVAILABLE: 正式设备灯光业务不可用")
    if (state.get("route") != args.route or args.route not in (profile.get("routes") or ())
            or access.get("current_control_path") != args.route):
        raise RunError(f"LED_ROUTE_UNAVAILABLE: 当前真实控制路径未匹配 {args.route}")
    current = state_identity(state)
    if not all(current) or (identity is not None and current != identity):
        raise RunError("STALE_DEVICE: 服务或 LED Module 实例已变化")
    if not sdk_supports(state.get("sdk_version")):
        raise RunError(f"SDK_VERSION: LED Studio 需要 {SDK_PRODUCT_NAME}（{SDK_DISTRIBUTION}{SDK_REQUIREMENT}）")
    operations = {op.get("id") for op in target.get("operations", ()) if op.get("available") is True}
    driver = state.get("driver_settings") or {}
    effective = driver.get("effective") or {}
    if (driver.get("instance_id") != target.get("instance_id") or driver.get("state") != "active"
            or effective.get("mode") != "frame" or effective.get("fps") != args.fps):
        raise RunError(f"LED_SETTINGS_MISMATCH: 请在 EmoraOS Dev Kit Manager 确认全画面 / {args.fps} Hz")
    if state.get("active_control_api") is not True:
        raise RunError(f"LED_SETTINGS_SDK_UNAVAILABLE: 需要支持驱动准入的 {SDK_PRODUCT_NAME}")
    needed = {"led.control", "led.status.get", "led.output.get"}
    if needed - operations:
        raise RunError(f"CASE_UNAVAILABLE: 操作不可用 {sorted(needed - operations)}")
    if not state.get("features", {}).get("canvas"):
        raise RunError("CASE_UNAVAILABLE: canvas")
    return current


def check_active(state, args, writer, stream):
    led = led_state(state)
    claim = led.get("writer") or {}
    fps = ((state.get("driver_settings") or {}).get("effective") or {}).get("fps")
    outer = (state.get("selected") or {}).get("led") or {}
    facts = {
        "active": state.get("active"), "claimed": state.get("claimed"), "writer_id": state.get("writer_id"),
        "device_writer": claim.get("writer_id"), "writer_route": claim.get("route_preference"),
        "on": led.get("on"), "mode": led.get("mode"), "fps": fps, "stream_id": led.get("stream_id"),
    }
    expected = dict(active=True, claimed=True, writer_id=writer, device_writer=writer,
                    writer_route=args.route, on=True, mode="frame", fps=args.fps, stream_id=stream)
    if "writer" not in led and "writer" not in outer and facts["claimed"] is False:
        facts["claimed"] = None  # Studio computes claimed from the same projected writer.
    changed = [key for key, actual in facts.items() if actual is not None and actual != expected[key]]
    if (("writer" in led and led["writer"] is None) or ("writer" in outer and outer["writer"] is None)
            or ("writer_id" in state and state["writer_id"] is None)):
        changed.append("writer_released")
    if ("stream_id" in led and led["stream_id"] is None) or (
            "stream_id" in outer and outer["stream_id"] != stream):
        changed.append("stream_retired_or_changed")
    if (outer.get("writer") or {}).get("writer_id") not in (None, writer):
        changed.append("catalog_writer")
    if led.get("fps") is not None and led["fps"] != args.fps:
        changed.append("stream_fps")
    if led.get("configured_on") is False or led.get("output_mutation_blocked") is True:
        changed.append("stream_not_configured_or_fenced")
    missing = [key for key, actual in facts.items() if actual is None]
    detail = dict(missing=missing, changed=changed, expected=expected, observed=facts)
    if changed:
        raise RunError("OUTPUT_INTERRUPTED: 原画面会话的控制状态明确变更", detail)
    if missing or not writer or not stream:
        raise FrameStateUnconfirmed("OUTPUT_STATE_UNCONFIRMED: 原画面会话的控制读回字段不完整", detail)


def confirm_active(studio, state, args, identity, writer, stream, events):
    """Re-read an incomplete frame projection once, without rewriting the stream."""
    try:
        check_active(state, args, writer, stream)
    except FrameStateUnconfirmed as first:
        write_line(events, dict(event="frame_state_incomplete", detail=first.detail,
                                state=measurement(state, None, "frame_state_before_retry")))
        events.flush()
        time.sleep(FRAME_STATE_RECHECK_SECONDS)
        state = studio.call("status")
        write_line(events, measurement(state, None, "frame_state_retry"))
        events.flush()
        check_target(state, args, identity)
        check_active(state, args, writer, stream)
    return state


@contextmanager
def journal_read(events, phase, args, *, identity=None, boot=None, writer=None):
    """Flush the original read and its time bounds before an abort can stop the writer."""
    record = dict(event="sample_rejected", phase=phase,
                  expected=dict(uid=args.uid, route=args.route, identity=identity, boot=boot, writer_id=writer),
                  started_unix_ms=time.time_ns() // 1_000_000, started_monotonic_ns=time.monotonic_ns())
    try:
        yield record
    except (RunError, KeyError, TypeError, ValueError) as error:
        record.update(error=str(error), detail=getattr(error, "detail", None),
                      finished_unix_ms=time.time_ns() // 1_000_000, finished_monotonic_ns=time.monotonic_ns())
        write_line(events, record)
        events.flush()
        raise


def sample(studio, state, args, *, running, status_only=False, periodic_frame=False, record=None):
    query = "?status_only=1" if status_only else "?periodic_frame=1" if periodic_frame else ""
    evidence = studio.call("evidence" + query)
    if record is not None:
        record["evidence"] = evidence
    return validate_sample(evidence, state, args, running=running)


def wireless_status_missed(error, identity, route):
    """Recognize both refused reads of the same active wireless route."""
    envelope = (error.detail or {}).get("result") or {}
    body = envelope.get("result") or {}
    status_read = body.get("status_read") or {}
    first = status_read.get("first_refusal") or {}
    if (route.get("kind") != "wireless" or body.get("kind") != "status" or body.get("route") != route
            or body.get("instance_id") != identity[1] or body.get("device_applied") is not False
            or body.get("sample") is not None or status_read.get("state") != "busy"):
        return False
    for read in (first, body):
        proof = read.get("device_result") or {}
        original = read.get("original_operation") or {}
        if (read.get("status") != "NOT_EXECUTED" or read.get("device_accepted") is not False
                or (proof.get("code"), proof.get("stage"), proof.get("detail")) !=
                   (1, "terminal", WIRELESS_STATUS_UNSENT)
                or proof.get("confirmed_applied") is not False or proof.get("physical_output_verified") is not False
                or original.get("opcode") != 130 or not count(original.get("operation"))
                or original.get("boot") != route.get("boot")
                or original.get("owner_generation") != route.get("owner_generation")):
            return False
    return count(first["original_operation"]["operation"]) != count(body["original_operation"]["operation"])


def validate_sample(evidence, state, args, *, running):
    if ((evidence.get("service_instance"), evidence.get("instance_id")) != state_identity(state)
            or str(evidence.get("uid", "")).upper() != args.uid):
        raise RunError("STALE_DEVICE: 状态和设备读取来自不同实例")
    if evidence.get("route") != args.route:
        raise RunError("LED_ROUTE_UNAVAILABLE: 设备状态读取确认当前路径已改变")
    # A later status check after an unknown output must not mask the first observation.
    boot = None
    for reading in evidence.get("status_reads") or [evidence]:
        status = reading.get("status") or {}
        facts = status.get("status_facts") or status
        if reading.get("status_valid") is not True or status.get("state") != ("running" if running else "idle"):
            raise RunError("DEVICE_STATE_UNCONFIRMED: 需要同实例的当前五态读回")
        current_boot, _ = device_stamp(status)
        receipt = (reading.get("receipt") or {}).get("result") or {}
        route = receipt.get("route") or {}
        if ((route and (route.get("uid") != args.uid or route.get("kind") != args.route
                        or count(route.get("boot")) != current_boot))
                or ("instance_id" in receipt and receipt["instance_id"] != evidence.get("instance_id"))):
            raise RunError("STALE_DEVICE: 查询原始回执与本次采样的 LED Module、路径或启动代不符")
        if boot is not None and current_boot != boot:
            raise RunError("DEVICE_REBOOTED: 本次读回期间 LED Module 启动代改变")
        boot = current_boot
        if (facts.get("protection_latched") is True or facts.get("low_voltage_suppressed") is True
                or (status.get("output_fault") or {}).get("state") == "active"):
            raise RunError("BOARD_PROTECTION: LED Module 保护已触发或使用了临时低压抑制固件")
    return evidence


def confirmed_release(record, args, instance, boot):
    release = record.get("release") or {}
    body = (release.get("response") or {}).get("result") or {}
    route = body.get("route") or {}
    operation = body.get("original_operation") or {}
    return (release.get("status") == "APPLIED" and release.get("device_applied") is True
            and release.get("fixture") is False and bool(release.get("request_id")) and bool(release.get("command_id"))
            and body.get("kind") == "release" and body.get("instance_id") == instance
            and str(route.get("uid", "")).upper() == args.uid and route.get("kind") == args.route
            and count(route.get("boot")) == count(operation.get("boot")) == boot
            and bool(count(operation.get("operation"))))


def pattern(sequence):
    """8×8 row-major white at 1/255. The first 24 pixels encode the source slot."""
    markers = [sequence >> bit & 1 for bit in range(24)]
    for y in range(3, 8):
        for x in range(8):
            markers.append(int(x == sequence // 5 % 8 or (y == 7 and x in (0, 7))))
    return [level for level in markers for _ in range(3)]


def measurement(state, evidence, event):
    target = state["selected"]
    return dict(event=event, unix_ms=time.time_ns() // 1_000_000,
                service=state["service"], device={key: target.get(key) for key in
                ("id", "uid", "instance_id", "connection", "firmware", "driver_identity", "network",
                 "led_profile", "led")}, driver_settings=state.get("driver_settings"), command=state.get("last_command"),
                response=state.get("last_result"), evidence=evidence)


def deltas(first, last):
    old, new = (led_state(state).get("counters") or {} for state in (first, last))
    result = {}
    for key in FRAME_COUNTERS:
        before, after = count(old.get(key)), count(new.get(key))
        result[key] = after - before if before is not None and after is not None and before <= after else None
    return result


def count(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 20:
        return int(value)
    return None


def read_frame_sample(studio, kind, stage, args, identity, writer, stream, boot):
    record = dict(event=kind, stage=stage, unix_ms=time.time_ns() // 1_000_000)
    try:
        result = studio.call(kind.replace("_", "-"))
        record.update(result)
        sample = result.get("sample") or {}
        expected_path = "wired_usb" if args.route == "usb" else "wireless"
        path_ok = (result.get("route") == args.route if kind == "frame_runtime_counts"
                   else sample.get("path") == expected_path)
        if ((result.get("service_instance"), result.get("instance_id")) != identity
                or result.get("uid") != args.uid or result.get("writer_id") != writer
                or sample.get("stream_id") != stream or count(sample.get("boot")) != boot or not path_ok):
            raise RunError("STALE_FRAME_SAMPLE: 画面计数读回与本场不符")
    except RunError as error:
        record.update(error=str(error), detail=error.detail)
    record["finished_unix_ms"] = time.time_ns() // 1_000_000
    return record


def frame_counts_delta(records, kind):
    """Use each counter's own clock and reject a change anywhere in the sampled interval."""
    if not records or records[0]["stage"] != "before" or records[-1]["stage"] != "after":
        return None
    runtime = kind == "frame_runtime_counts"
    keys = (("accepted", "replaced", "rejected", "driver_submitted", "driver_refused") if runtime else
            ("accepted", "superseded", "unique_outputs"))
    fields = ("stream_id", "boot", "owner_generation", "clock_domain") + (
        ("stream_revision", "context", "service_instance") if runtime else ("session", "source_revision", "path"))
    first = previous = scope = None
    for record in records:
        sample = record.get("sample") or {}
        identity = tuple(record.get(k) for k in ("uid", "service_instance", "instance_id", "writer_id", "route"))
        current = identity + tuple(sample.get(k) for k in fields)
        clock = "service_monotonic_us" if runtime else "led_boot_us"
        if not runtime and sample.get("path") == "wireless":
            if not sample.get("business_session") or sample["business_session"] != sample.get("session"):
                return None
        if ("error" in record or None in current or (scope is not None and current != scope)
                or sample.get("clock_domain") != clock or (not runtime and sample.get("counter_saturated") is not False)):
            return None
        values = (sample.get("counters") or {}) if runtime else sample
        ticks = count(sample.get("sample_service_us" if runtime else "sample_local_us"))
        counts = tuple(count(values.get(k)) for k in keys)
        if (ticks is None or None in counts or
                (previous and (ticks <= previous[0] or any(x < y for x, y in zip(counts, previous[1]))))):
            return None
        scope, previous = current, (ticks, counts)
        first = first or previous
    return dict(elapsed_us=ticks - first[0], clock_domain=clock,
                counts={k: v - start for k, v, start in zip(keys, counts, first[1])})


def arrival_delta(first, last):
    keys = ("uid", "service_instance", "instance_id", "writer_id")
    fields = ("stream_id", "boot", "owner_generation", "epoch", "business_session", "context",
              "revision", "wire_stream_id", "path", "clock_domain")
    a, b = first.get("sample") or {}, last.get("sample") or {}
    if (any(first.get(k) is None or first[k] != last.get(k) for k in keys)
            or any(a.get(k) is None or a[k] != b.get(k) for k in fields)
            or a.get("counter_saturated") is not False or b.get("counter_saturated") is not False):
        return None
    start, end = count(a.get("admitted_total")), count(b.get("admitted_total"))
    ts, te = count(a.get("sample_local_us")), count(b.get("sample_local_us"))
    if None in (start, end, ts, te) or end < start or te <= ts:
        return None
    return end - start


def device_stamp(value):
    stamp = value.get("device_time") or {}
    boot, observed = count(stamp.get("boot")), count(stamp.get("value"))
    if not boot or observed is None or stamp.get("clock_domain") != "device_boot_ms":
        raise RunError("DEVICE_TIME_UNAVAILABLE: 缺少真实设备启动代或原采样时间")
    return boot, observed


def verified_output(evidence, boot, since):
    output = evidence.get("output") or {}
    try:
        output_boot, observed = device_stamp(output)
    except RunError:
        return None
    if (evidence.get("output_valid") is True and output.get("source") == "rf_driver"
            and output_boot == boot and 0 < (observed - since) % (2**32) < 2**31
            and output.get("historical_hardware_output_completed") is True
            and output.get("probe") is False and output.get("black") is False):
        return observed
    return None


def output_counter(evidence, boot):
    output = evidence.get("output") or {}
    counter = output.get("counter") or {}
    total, sampled = count(counter.get("successful_frames")), count(counter.get("sampled_local_us"))
    if (evidence.get("output_valid") is True and output.get("source") == "rf_driver"
            and counter.get("scope") == OUTPUT_SCOPE and counter.get("clock_domain") == "device_boot_us"
            and count(counter.get("boot")) == boot and total is not None and sampled is not None):
        return total, sampled
    return None


def output_rate(first, last, boot):
    if first is None or last is None or last[0] < first[0] or last[1] <= first[1]:
        return None
    completed, elapsed = last[0] - first[0], last[1] - first[1]
    return dict(boot=boot, scope=OUTPUT_SCOPE, successful_frames=completed, elapsed_us=elapsed,
                rate_hz=round(completed * 1_000_000 / elapsed, 3), first_device_us=first[1], last_device_us=last[1])


def link_deltas(first, last):
    if not first or not last:
        return None
    identity = ("uid", "device_id", "instance_id", "boot_epoch", "usb_generation", "clock", "scope")
    if (first.get("clock") != "local_tim2_us" or first.get("scope") != "local_usb_device_boot"
            or not count(first.get("boot_epoch")) or any(first.get(k) != last.get(k) for k in identity)):
        return None

    def difference(a, b):
        old, new = count(a), count(b)
        return new - old if old is not None and new is not None and new >= old else None

    elapsed = difference(first.get("sampled_local_us"), last.get("sampled_local_us"))
    if not elapsed:
        return None
    value = {k: first.get(k) for k in identity}
    value["elapsed_us"] = elapsed
    busy = difference(first.get("channel_busy_us"), last.get("channel_busy_us"))
    value["channel_busy_us"] = busy
    value["channel_busy_fraction"] = busy / elapsed if busy is not None else None
    for layer, directions in (("rf", ("tx", "rx")), ("usb", ("in", "out"))):
        old, new = first.get(layer), last.get(layer)
        value[layer] = None
        if not old or not new or old.get("source") != new.get("source"):
            continue
        sub = value[layer] = {"source": old.get("source")}
        for direction in directions:
            a, b = old.get(direction) or {}, new.get(direction) or {}
            fields = ("frames", "bytes", "dropped_frames", "retry_frames")
            if layer == "usb" and direction == "out":
                fields += ("duplicate_frames",)
            delta = sub[direction] = {k: difference(a.get(k), b.get(k)) for k in fields}
            amount = delta["bytes"]
            delta["bytes_per_second"] = round(amount * 1_000_000 / elapsed, 3) if amount is not None else None
    return value


def send_slot(studio, settings, instance, stream, slot, created, count, *, writer=None,
              settings_revision=None, alternate_colors=False, template_stress=False):
    if not stream or alternate_colors or template_stress:
        raise RunError(f"{FRAME_ONLY_CODE}: {FRAME_ONLY_MESSAGE}")
    return studio.call("frame", dict(instance_id=instance, stream_id=stream, sequence=str(slot),
                                    created_at_unix_ms=str(created), rgb=pattern(slot)))


def run_window(studio, args, opened, baseline, settings, events, inputs, report):
    identity = state_identity(opened)
    writer = opened.get("writer_id")
    stream = ((opened.get("selected") or {}).get("led") or {}).get("stream_id") or led_state(opened).get("stream_id")
    if not writer or not stream:
        raise FrameStateUnconfirmed("OUTPUT_STATE_UNCONFIRMED: 启动回执缺少可绑定的首个 writer 或画面流编号",
                                    dict(writer_id=writer, stream_id=stream))
    opened = confirm_active(studio, opened, args, identity, writer, stream, events)
    report["window"] = {"target_seconds": args.seconds, "elapsed_seconds": 0.0}
    scheduled = args.fps * args.seconds
    totals = report["source"] = dict(scheduled=scheduled, generated=0, locally_queued=0, locally_skipped=0)
    boot, since = device_stamp(baseline["status"])
    kinds = ["frame_arrivals"]
    if getattr(args, "frame_counts", False):
        kinds.extend(("frame_runtime_counts", "frame_display_counts"))
    frame_samples = {kind: [] for kind in kinds}

    def take_frame_samples(stage):
        return [read_frame_sample(studio, kind, stage, args, identity, writer, stream, boot) for kind in kinds]

    def keep_frame_samples(records):
        for record in records:
            frame_samples[record["event"]].append(record)
            write_line(events, record)
        events.flush()
    keep_frame_samples(take_frame_samples("before"))
    times = set()
    missed_output_samples = recovered_status_reads = 0
    missed_status_samples = 0
    status_gap_pending = False
    opened_route = (opened.get("last_command") or {}).get("route") or {}
    first_output = last_output = first_link = last_link = None
    last_minute = 0
    def observe(minute=None):
        with journal_read(events, "running", args, identity=identity, boot=boot, writer=writer) as record:
            state = record["state"] = studio.call("status")
            check_target(state, args, identity)
            state = confirm_active(studio, state, args, identity, writer, stream, events)
            record["state"] = state
            evidence = sample(studio, state, args, running=True, periodic_frame=True, record=record)
            if device_stamp(evidence["status"])[0] != boot:
                raise RunError("DEVICE_REBOOTED: LED Module 启动代改变")
        if minute:
            intake = take_frame_samples(minute)
        elif evidence.get("status_read_attempts") and "frame_display_counts" in kinds:
            intake = [read_frame_sample(studio, "frame_display_counts", "status-retry", args,
                                        identity, writer, stream, boot)]
        else:
            intake = None
        return state, evidence, intake

    def log_sample(value):
        nonlocal first_output, last_output, first_link, last_link, missed_output_samples, recovered_status_reads
        state, evidence, intake = value
        if intake is not None:
            keep_frame_samples(intake)
        write_line(events, measurement(state, evidence, "running"))
        events.flush()
        if evidence.get("status_read_attempts"):
            recovered_status_reads += 1
        if evidence.get("output") is None and evidence.get("output_counter_error"):
            missed_output_samples += 1
        timestamp = verified_output(evidence, boot, since)
        if timestamp is not None:
            times.add(timestamp)
        counter = output_counter(evidence, boot)
        if counter is not None:
            first_output = first_output or counter
            last_output = counter
        link = evidence.get("link_telemetry")
        if link:
            first_link = first_link or link
            last_link = link
        return state

    def consume_observation(future):
        nonlocal missed_status_samples, status_gap_pending
        try:
            log_sample(future.result())
        except RunError as error:
            if not wireless_status_missed(error, identity, opened_route):
                raise
            # journal_read already preserves both refusals. Allow one
            # missing sample and promptly check safety on the same writer.
            missed_status_samples += 1
            if status_gap_pending:
                raise
            status_gap_pending = True
        else:
            status_gap_pending = False
        return status_gap_pending

    # Device queries can wait behind the product driver. Poll on one
    # separate worker and never catch up old producer slots.
    driver = opened["driver_settings"]
    period = 1000 * driver["effective"]["period_us"]
    slot = last_sdk = 0
    begin = time.monotonic_ns()
    end = begin + args.seconds * 1_000_000_000
    next_sample = begin
    pending = None
    try:
        with ThreadPoolExecutor(max_workers=1) as observer:
            while (now := time.monotonic_ns()) < end:
                if pending is not None and pending.done():
                    if consume_observation(pending):
                        next_sample = min(next_sample, now + MISSED_STATUS_RECHECK_NS)
                    pending = None
                if now >= next_sample and pending is None:
                    minute = (now - begin) // 60_000_000_000
                    stage = f"minute-{minute}" if minute and minute != last_minute else None
                    last_minute = minute
                    pending = observer.submit(observe, stage)
                    next_sample = now + SAMPLE_NS
                current_slot = 1 + (now - begin) // period
                if current_slot > slot:
                    slot = current_slot
                    created = time.time_ns() // 1_000_000
                    record = dict(source_slot=slot, created_at_unix_ms=created, expires_at_unix_ms=created + 200,
                                  lateness_ns=now - (begin + (slot - 1) * period))
                    totals["generated"] += 1
                    try:
                        reply = send_slot(studio, settings, identity[1], stream, slot, created, totals["generated"])
                    except RunError as error:
                        write_line(inputs, {**record, "error": str(error), "detail": error.detail})
                        raise
                    write_line(inputs, {**record, "receipt": reply, "local_call_ns": time.monotonic_ns() - now})
                    if reply.get("accepted") is True:
                        sdk_sequence = count(reply.get("sequence"))
                        if sdk_sequence is None or sdk_sequence <= last_sdk or str(slot) != reply.get("input_sequence"):
                            raise RunError("FRAME_SEQUENCE_MISMATCH: LED Studio 回执与原画面不匹配")
                        last_sdk = sdk_sequence
                        totals["locally_queued"] += 1
                    else:
                        totals["locally_skipped"] += 1
                    if totals["generated"] % 256 == 0:
                        inputs.flush()
                wake = min(end, now + 50_000_000, begin + slot * period)
                time.sleep(max(0, wake - time.monotonic_ns()) / 1_000_000_000)
            if pending is not None:
                consume_observation(pending)
            keep_frame_samples(take_frame_samples("after"))
            final = log_sample(observe())
    finally:
        elapsed_ns = min(time.monotonic_ns(), end) - begin
        span = elapsed_ns / 1e9
        report["window"]["elapsed_seconds"] = round(span, 6)
        elapsed_planned = min(scheduled, max(0, (elapsed_ns + period - 1) // period))
        report["window"]["source_duration_complete"] = elapsed_ns == end - begin
        totals["scheduled_in_elapsed_window"] = elapsed_planned
        totals["skipped_in_elapsed_window"] = elapsed_planned - totals["generated"]
        totals["scheduled_after_window_end"] = totals["scheduled"] - elapsed_planned
        totals["source_slots_missed"] = totals["scheduled"] - totals["generated"]
        totals["effective_hz"] = round(totals["generated"] / span, 3) if span else None
        report["distinct_recent_dma_completion_samples"] = len(times)
        report["status_reads_recovered"] = recovered_status_reads
        report["status_samples_unconfirmed"] = missed_status_samples
        report["output_samples_unconfirmed"] = missed_output_samples
        report["matrix_output"] = output_rate(first_output, last_output, boot)
        report["link_telemetry"] = link_deltas(first_link, last_link)
        for kind in kinds[1:]:
            records = frame_samples[kind]
            report[kind] = dict(samples=len(records), failed=sum("error" in r for r in records),
                                delta=frame_counts_delta(records, kind))
    counters = deltas(opened, final)
    arrivals = frame_samples["frame_arrivals"]
    exact = arrival_delta(arrivals[0], arrivals[-1]) if len(arrivals) >= 2 else None
    display = (report.get("frame_display_counts") or {}).get("delta")
    if display:
        report["unique_electrical_output_hz"] = round(
            display["counts"]["unique_outputs"] * 1_000_000 / display["elapsed_us"], 3)
    counters["slave_mcu_admitted"] = exact
    report["frame_arrivals"] = dict(samples=len(arrivals), admitted=exact,
                                    failed=sum("error" in x for x in arrivals))
    return counters


def frame_measurement_gaps(report, use_frame_counts):
    arrivals = report.get("frame_arrivals") or {}
    gaps = []
    if arrivals.get("failed"):
        gaps.append("部分灯端画面接纳快照缺失，请查看逐分钟原回执")
    if use_frame_counts:
        for kind in ("frame_runtime_counts", "frame_display_counts"):
            if (report.get(kind) or {}).get("delta") is None:
                gaps.append(f"{kind} 缺少同段首末计数")
        if arrivals.get("admitted") is None:
            gaps.append("MCU 接纳缺少同段首末计数")
    elif any(value is None for value in report["service_counter_deltas"].values()):
        gaps.append("正式逐帧计数不完整，末次输出不能补算")
    return gaps


def run(studio, args, events, inputs, report):
    if retired_invocation(args):
        raise RunError(f"{FRAME_ONLY_CODE}: {FRAME_ONLY_MESSAGE}")
    with journal_read(events, "before", args) as record:
        state = record["state"] = studio.call("status")
        identity = check_target(state, args)
        report["sdk_version"] = state["sdk_version"]
        read_timing = getattr(args, "output_timing", False)
        if state.get("active") or led_state(state).get("writer") or led_state(state).get("on") is not False:
            raise RunError("WRITER_BUSY: 请为每个场景使用独立且停止输出的 LED Studio")
        before = sample(studio, state, args, running=False, record=record)
        boot, _ = device_stamp(before["status"])
    report["preflight_output_counter_available"] = output_counter(before, boot) is not None
    report["preflight_link_telemetry_available"] = before.get("link_telemetry") is not None
    write_line(events, measurement(state, before, "before"))
    events.flush()
    if args.check:
        report["status"] = "READY"
        return

    settings = {"brightness": 1}
    report["settings"] = settings
    writer = None
    startup_error = None
    start_attempted = False
    report["status"] = "FAILED"
    try:
        try:
            body = dict(settings=settings, engineering_readback=True)
            body.update(instance_id=identity[1], settings_revision=state["driver_settings"]["revision"])
            start_attempted = True
            started = studio.call("start", body)
        except RunError as error:
            if (error.detail or {}).get("startup_cleanup") is not None:
                startup_error = error.detail
                report["startup_error"] = startup_error
                write_line(events, dict(event="startup_error", detail=startup_error))
            raise
        writer = started.get("writer_id")
        write_line(events, measurement(started, None, "start"))
        events.flush()
        with journal_read(events, "start", args, identity=identity, boot=boot, writer=writer) as record:
            record["state"] = started
            check_target(started, args, identity)
        report["service_counter_deltas"] = run_window(studio, args, started, before, settings, events, inputs, report)
        if read_timing:
            try:
                view = studio.call("output-timing")
                capture = view.get("capture") or {}
                if ((view.get("service_instance"), view.get("instance_id")) != identity
                        or view.get("uid") != args.uid or view.get("route") != args.route
                        or view.get("writer_id") != writer
                        or (capture.get("capture_id") or {}).get("boot") != boot):
                    raise RunError("STALE_TIMING_CAPTURE: 时序读回与本场控制权或 LED Module 启动代不匹配")
                report["output_timing"] = capture
                write_line(events, dict(event="output_timing", evidence=view))
                if capture.get("source") != "frames":
                    report["output_timing_error"] = "冻结快照的输出来源与本场模式不符"
            except RunError as error:
                report["output_timing_error"] = str(error)
    finally:
        begin_cleanup(events)
        report["shutdown_power_off_confirmed"] = False
        stop_proof_available = False
        try:
            # An ambiguous START is never repeated. Only stop the original
            # writer, guarded within the same Studio lock as the stop action.
            current = studio.call("status")
            current_writer = current.get("writer_id")
            same_instance = state_identity(current) == identity
            original_writer = writer or (current_writer if same_instance and start_attempted else None)
            if (startup_error is None and same_instance and current.get("claimed") and start_attempted
                    and current_writer and original_writer == current_writer):
                try:
                    stopped = studio.call("stop", dict(instance_id=identity[1], expected_writer_id=current_writer,
                                                       engineering_readback=True))
                    write_line(events, measurement(stopped, None, "stop"))
                except RunError as error:
                    report["shutdown_stop_error"] = str(error)
                    write_line(events, dict(event="stop_error", writer_id=current_writer, detail=error.detail))
                    current = studio.call("status")
                else:
                    current = stopped if stopped.get("last_release") else studio.call("status")
            passive = current.get("passive_stop") or {}
            if writer and passive.get("writer_id") == writer:
                report["passive_stop"] = passive
                write_line(events, dict(event="passive_stop", evidence=passive))
            original = current.get("last_release") or {}
            if startup_error is not None:
                original = {**startup_error["startup_cleanup"], "release": startup_error.get("release_result")}
                if ((original.get("service_instance"), original.get("instance_id")) != identity
                        or original.get("uid") != args.uid or original.get("route") != args.route
                        or original.get("identity_mismatch") is True
                        or (original.get("boot") is not None and count(original["boot"]) != boot)):
                    raise RunError("STALE_DEVICE: 启动收尾与原 LED Module、路径或启动代不符")
            elif (not original_writer or original.get("writer_id") != original_writer
                    or (original.get("service_instance"), original.get("instance_id")) != identity):
                original = None
            if original is not None:
                report["shutdown_release"] = original
                write_line(events, dict(event="shutdown_release", evidence=original))
                report["shutdown_release_confirmed"] = confirmed_release(original, args, identity[1], boot)
                receipt = ((original.get("release") or {}).get("response") or {}).get("result") or {}
                stop_proof_available = "output_stopped" in receipt
                if stop_proof_available:
                    report["shutdown_user_output_stopped"] = (True if report["shutdown_release_confirmed"]
                                                               and receipt["output_stopped"] is True else None)
                writer_readback = original.get("writer_readback")
                report["shutdown_writer_cleared"] = None if writer_readback is None else writer_readback["writer_id"] is None
            readback = original and original.get("readback")
            loss = current.get("route_shutdown") or {}
            if ((loss.get("service_instance"), loss.get("instance_id")) == identity
                    and loss.get("uid") == args.uid and count(loss.get("target_boot")) == boot):
                report["shutdown_route_loss"] = loss
                power_on = report["shutdown_current_power_on"] = reported_power_on(state, loss.get("current_power_on"))
                write_line(events, dict(event="shutdown_route_loss", evidence=loss))
                if not readback:
                    report["shutdown_power_off_confirmed"] = None if power_on is None else not power_on
                    report.setdefault("shutdown_release_confirmed", False)
                    raise RunError("LED_ROUTE_CHANGED: 原路由已失效，关断回执与供电分别记录", loss)
            with journal_read(events, "after", args, identity=identity, boot=boot, writer=writer) as record:
                record.update(state=current, evidence=readback)
                if state_identity(current) != identity and not (
                        readback and original.get("readback_path") == "verified_wireless_route"
                        and (readback.get("service_instance"), readback.get("instance_id")) == state_identity(current)
                        and readback.get("service_instance") == identity[0] and args.route == "wireless"):
                    raise RunError("STALE_DEVICE: 停灯后的当前实例无法对应原 LED Module")
                if original and not readback and original.get("readback_error"):
                    failed = original.get("route_recheck_error") or original["readback_error"]
                    raise RunError(f"{failed['code']}: 关断后状态读回未确认", failed)
                after = (validate_sample(readback, current, args, running=False) if readback else
                         sample(studio, current, args, running=False, status_only=bool(original or "passive_stop" in report), record=record))
                if device_stamp(after["status"])[0] != boot:
                    raise RunError("DEVICE_REBOOTED: 停灯期间 LED Module 启动代改变")
            write_line(events, measurement(current, after, "after"))
            facts = after["status"].get("status_facts") or after["status"]
            powered = reported_power_on(state, facts.get("powered"))
            report["shutdown_power_off_confirmed"] = None if powered is None else not powered
            led = led_state(current)
            announced = (led.get("writer") or {}).get("writer_id")
            released = announced is None and led.get("on") is False
            if original:
                released = report["shutdown_release_confirmed"] and report["shutdown_writer_cleared"] is True
            elif writer and announced == writer and passive.get("writer_id") == writer:
                released = confirmed_release(passive, args, identity[1], boot)
            stopped = (report.get("shutdown_user_output_stopped") if stop_proof_available
                       else report["shutdown_power_off_confirmed"])
            report["shutdown_confirmed"] = current.get("active") is False and released and stopped is True
        except (RunError, KeyError) as error:
            report["shutdown_error"] = str(error)
            report["shutdown_confirmed"] = False
        events.flush()
    gaps = []
    if not report["shutdown_confirmed"]:
        if stop_proof_available and report.get("shutdown_user_output_stopped") is None:
            gaps.append("原用户画面停止未确认")
        elif not stop_proof_available and not report["shutdown_power_off_confirmed"]:
            gaps.append("关断后矩阵断电读回未确认")
        elif report.get("shutdown_writer_cleared") is False:
            gaps.append("停灯后仍读到控制持有人")
        elif report.get("shutdown_release_confirmed") and report.get("shutdown_writer_cleared") is None:
            gaps.append("停灯后控制权未确认")
        else:
            gaps.append("原租约释放结果未确认")
    if report["distinct_recent_dma_completion_samples"] < 2:
        gaps.append("当前 LED Module 的真实普通画面完成样本不足")
    if report.get("output_samples_unconfirmed"):
        gaps.append("部分电气输出采样返回未知，已保留独立状态读回")
    if report.get("status_samples_unconfirmed"):
        gaps.append("无线状态采样遇到连续 BUSY，已保留拒绝原号和缺失样本")
    if report["source"]["source_slots_missed"]:
        gaps.append("生产者未覆盖全部计划发送槽位")
    if read_timing and report.get("output_timing_error"):
        gaps.append("本场输出时序采样不完整")
    gaps.extend(frame_measurement_gaps(report, getattr(args, "frame_counts", False)))
    report["evidence_gaps"] = gaps
    report["status"] = ("EVIDENCE_INCOMPLETE" if gaps else
                        "CAPTURED_30_MIN" if args.seconds == CASE_SECONDS else "CAPTURED_SHORT")


RETIRED_SWITCHES = ("local_effect_updates", "template_stress", "template_queue",
                    "periodic_template_admission", "alternate_template_colors")


def retired_invocation(args):
    return (getattr(args, "mode", "frame") != "frame"
            or any(getattr(args, name, False) for name in RETIRED_SWITCHES)
            or getattr(args, "stress_socket", None) is not None
            or getattr(args, "template_effect", None) is not None)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080, help="Loopback port of the running LED Studio")
    parser.add_argument("--uid", required=True, type=str.upper)
    parser.add_argument("--route", required=True, choices=("usb", "wireless"))
    parser.add_argument("--mode", default="frame", help=argparse.SUPPRESS)
    parser.add_argument("--fps", required=True, type=int, metavar="{25,50}", help="Expected active frame rate")
    parser.add_argument("--out", required=True, type=Path, help="New evidence directory")
    parser.add_argument("--check", action="store_true", help="Read-only preflight")
    for old in RETIRED_SWITCHES:
        parser.add_argument("--" + old.replace("_", "-"), action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--stress-socket", help=argparse.SUPPRESS)
    parser.add_argument("--template-effect", help=argparse.SUPPRESS)
    parser.add_argument("--frame-counts", action="store_true",
                        help="Read independent Host and LED display counters using SDK 0.2.16 or newer")
    parser.add_argument("--output-timing", action="store_true",
                        help="Capture LED timing once after the send window when the device supports it")
    parser.add_argument("--seconds", type=int, default=CASE_SECONDS, help="Shorter runs never count as 30 min")
    args = parser.parse_args(argv)
    if retired_invocation(args) or args.fps in (1, 5):
        parser.error(f"{FRAME_ONLY_CODE}: {FRAME_ONLY_MESSAGE}")
    if args.fps not in FRAME_RATES:
        parser.error("--fps expects 25 or 50")
    if not re.fullmatch(r"[0-9A-F]{24}", args.uid) or not 1 <= args.port <= 65535 or not 5 <= args.seconds <= CASE_SECONDS:
        parser.error("需要完整24位十六进制 UID、有效端口和 5–1800 秒")
    try:
        args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    except OSError as error:
        parser.exit(2, f"无法创建新的证据目录 {args.out} ({error})\n")
    report = dict(status="BLOCKED", uid=args.uid, route=args.route, mode=args.mode, fps=args.fps, brightness=1,
                  requested_seconds=args.seconds, preflight=args.check)
    report.update(workload="frame", frame_rate_hz=args.fps)

    capture = SoakEvidence(args.out)
    try:
        with catch_termination(), capture.open() as (events, inputs):
            run(Studio(args.port), args, events, inputs, report)
    except (RunError, KeyError, TypeError, ValueError, OSError, KeyboardInterrupt) as error:
        if isinstance(error, KeyboardInterrupt):
            report["status"] = "INTERRUPTED"
        elif isinstance(error, FrameStateUnconfirmed):
            report["status"] = "EVIDENCE_INCOMPLETE"
        elif report["status"] in {"READY", "CAPTURED_30_MIN", "CAPTURED_SHORT"}:
            report["status"] = "FAILED"
        report["error"] = str(error) or type(error).__name__
        if isinstance(error, RunError) and error.detail:
            report["error_detail"] = error.detail
    finally:
        saved = capture.finish(report)
    print(f"{report['status']}" + (f" {args.out / 'result.json'}" if saved else ""))
    if report.get("error"):
        print(report["error"], file=sys.stderr)
    return 0 if report["status"] in {"READY", "CAPTURED_30_MIN", "CAPTURED_SHORT"} else 2
