# File version: 0.3.34
# SPDX-License-Identifier: MIT
"""Run one real-hardware LED Studio case through the browser's local API."""
from __future__ import annotations

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
from queue import Full, Queue
import re
import sys
from threading import Event, Lock, Thread
import time
from urllib.parse import urlencode

from .. import (PERIODIC_TEMPLATE_SCHEMA, SDK_REQUIREMENT, periodic_template_available,
               sdk_supports, template_queue_capacity)
from .evidence import SoakEvidence, begin_cleanup, catch_termination, json_line


CASE_SECONDS = 1800
SAMPLE_NS = 10_000_000_000
TEMPLATE_DEADLINE_MS = 2000
HOST_SLOT_EXPIRED = "LED_TEMPLATE_SLOT_EXPIRED"
PERIODIC_STALE_DETAIL = {1: "renderer_missing", 2: "revision_mismatch", 3: "source_stale"}
TEMPLATE_RECOVERY_PROFILE = "finnox.led.template_recovery/1"
TEMPLATE_RECOVERY_READ_MS = 2000
FRAME_COUNTERS = ("accepted", "replaced", "expired", "rejected", "transport_submitted",
                  "driver_submitted", "slave_mcu_admitted", "slave_mcu_admitted_lower_bound",
                  "slave_mcu_unconfirmed", "slave_display_replaced", "device_applied", "physical_output")
OUTPUT_SCOPE = "successful_hardware_output_including_black_and_probe"
PERIODIC_COUNTS = ("mcu_admitted", "replaced_before_transfer", "electrical_outputs")
PERIODIC_SEGMENT = ("boot", "owner_generation", "session", "segment")


class RunError(RuntimeError):
    def __init__(self, message, detail=None):
        super().__init__(message)
        self.detail = detail


class PeriodicTemplateRejected(RunError):
    """The original was rejected, but this writing session cannot continue."""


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


def led_state(state):
    led = (state.get("selected") or {}).get("led") or {}
    return led.get("template") or led


def check_target(state, args, identity=None):
    target = state.get("selected") or {}
    profile = target.get("led_profile") or {}
    access = (target.get("network") or {}).get("access") or {}
    if (state.get("require_real") is not True or target.get("fixture") is not False
            or str(target.get("uid", "")).upper() != args.uid):
        raise RunError("REAL_DEVICE_REQUIRED: Studio 未锁定指定的真实灯板 UID")
    if (not state.get("ready") or profile.get("id") != "finnox.led/1"
            or profile.get("available") is not True or profile.get("live_adapter") is not True):
        raise RunError("LED_LIVE_ADAPTER_UNAVAILABLE: 正式设备灯光业务不可用")
    if (state.get("route") != args.route or args.route not in (profile.get("routes") or ())
            or access.get("current_control_path") != args.route):
        raise RunError(f"LED_ROUTE_UNAVAILABLE: 当前真实控制路径未匹配 {args.route}")
    current = state_identity(state)
    if not all(current) or (identity is not None and current != identity):
        raise RunError("STALE_DEVICE: 服务或灯板实例已变化")
    if not sdk_supports(state.get("sdk_version")):
        raise RunError(f"SDK_VERSION: Studio 需要 finnox-sdk {SDK_REQUIREMENT}")
    operations = {op.get("id") for op in target.get("operations", ()) if op.get("available") is True}
    driver = state.get("driver_settings") or {}
    effective = driver.get("effective") or {}
    expected_mode = "effect" if args.mode == "template" else "frame"
    if (driver.get("instance_id") != target.get("instance_id") or driver.get("state") != "active"
            or effective.get("mode") != expected_mode or effective.get("fps") != args.fps):
        raise RunError(f"LED_SETTINGS_MISMATCH: 请在 Finnox 设备管理确认 {expected_mode} / {args.fps} Hz")
    if state.get("active_control_api") is not True:
        raise RunError("LED_SETTINGS_SDK_UNAVAILABLE: 需要支持驱动准入的 Finnox SDK")
    needed = {"led.control", "led.status.get", "led.output.get"}
    if args.mode == "template":
        needed.add("led.effect")
    if needed - operations:
        raise RunError(f"CASE_UNAVAILABLE: 操作不可用 {sorted(needed - operations)}")
    feature = "effect" if args.mode == "template" else "canvas"
    if not state.get("features", {}).get(feature):
        raise RunError(f"CASE_UNAVAILABLE: {feature}")
    effect = getattr(args, "template_effect", None) or "chase"
    if args.mode == "template" and effect not in (profile.get("effects") or ()):
        raise RunError(f"CASE_UNAVAILABLE: 当前设备未开放 {effect} 模板")
    if getattr(args, "template_queue", False) and (
            args.mode != "template" or template_queue_capacity(target) is None
            or state.get("template_queue_api") is not True):
        raise RunError("TEMPLATE_QUEUE_UNAVAILABLE: 当前路径需要宣告队列容量的模板设备和配套 SDK")
    if getattr(args, "periodic_template_admission", False):
        if args.mode != "template" or template_queue_capacity(target) is None or not periodic_template_available(target, args.route):
            raise RunError("PERIODIC_TEMPLATE_UNAVAILABLE: 当前路径未宣告周期模板接纳")
        if state.get("periodic_template_api") is not True:
            raise RunError("PERIODIC_TEMPLATE_SDK_UNAVAILABLE: 当前 SDK 未提供周期模板与统计方法")
    return current


def check_active(state, args, writer, stream, *, allow_recovery=False):
    led = led_state(state)
    claim = led.get("writer") or {}
    native = led.get("source") == "rf_driver" and args.mode == "template"
    recovery = led.get("recovery") or {}
    expiry = count(recovery.get("expires_at_unix_ms"))
    now = time.time_ns() // 1_000_000
    recovery_pending = (allow_recovery and native and args.route == "wireless"
                        and recovery.get("state") == "pending" and bool(recovery.get("command_id"))
                        and recovery["command_id"] == led.get("pending_command_id")
                        and expiry is not None and now <= expiry <= now + TEMPLATE_RECOVERY_READ_MS)
    on = led.get("on")
    if native and on is None and led.get("pending_command_id"):
        on = led.get("configured_on")
    fps = ((state.get("driver_settings") or {}).get("effective") or {}).get("fps")
    if (not state.get("active") or not state.get("claimed") or state.get("writer_id") != writer
            or claim.get("writer_id") != writer or claim.get("route_preference") != args.route or on is not True
            or led.get("mode") != ("effect" if args.mode == "template" else "frame")
            or fps != args.fps or led.get("stream_id") != stream
            or (native and (led.get("dark_armed") is not False
                            or (led.get("output_mutation_blocked") is not False and not recovery_pending)))):
        raise RunError("OUTPUT_INTERRUPTED: 原控制权、灯效、画面流或帧率已改变")
    return recovery_pending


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
            raise RunError("STALE_DEVICE: 查询原始回执与本次采样的灯板、路径或启动代不符")
        if boot is not None and current_boot != boot:
            raise RunError("DEVICE_REBOOTED: 本次读回期间灯板启动代改变")
        boot = current_boot
        if (facts.get("protection_latched") is True or facts.get("low_voltage_suppressed") is True
                or (status.get("output_fault") or {}).get("state") == "active"):
            raise RunError("BOARD_PROTECTION: 灯板保护已触发或使用了临时低压抑制固件")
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


def periodic_statistics(studio, args, identity, boot, *, writer=None, owner=None):
    query = {"instance_id": identity[1]}
    if writer is not None:
        query["expected_writer_id"] = writer
    evidence = studio.call("template-admission?" + urlencode(query))
    raw = evidence.get("sample") or {}
    counts = raw.get("counts") or {}
    scope = tuple(count(raw.get(key)) for key in PERIODIC_SEGMENT)
    values = tuple(count(counts.get(key)) for key in PERIODIC_COUNTS)
    timestamp = count(raw.get("sampled_device_us"))
    if (tuple(evidence.get(key) for key in ("service_instance", "instance_id")) != identity
            or evidence.get("uid") != args.uid or evidence.get("writer_id") != writer
            or raw.get("schema") != PERIODIC_TEMPLATE_SCHEMA or raw.get("path") != args.route
            or raw.get("clock_domain") != "led_boot_us" or scope[0] != boot
            or any(value is None or value > 0xffffffff for value in scope + values)
            or not timestamp or timestamp > 0xffffffffffffffff):
        raise RunError("PERIODIC_TEMPLATE_SNAPSHOT_MISMATCH: 统计路径、身份或数值不符", evidence)
    _, measured_owner, session, segment = scope
    admitted, replaced, outputs = values
    if ((segment == 0 and any((measured_owner, session, admitted, replaced, outputs)))
            or (segment and (not all((measured_owner, session, admitted)) or (owner and measured_owner != owner)))
            or replaced + outputs > admitted):
        raise RunError("PERIODIC_TEMPLATE_SNAPSHOT_MISMATCH: 周期模板统计段或累计不符", evidence)
    for name, amount in (("last_admitted", admitted), ("last_electrical_output", outputs)):
        original = raw.get(name)
        if (name not in raw or (not amount and original is not None)
                or (amount and (not isinstance(original, dict) or not all(
                    0 < (count(original.get(key)) or 0) <= 0xffffffff for key in ("operation", "runtime_revision"))))):
            raise RunError("PERIODIC_TEMPLATE_SNAPSHOT_MISMATCH: 统计缺少对应原号和修订", evidence)
    return evidence


def periodic_deltas(first, last):
    before, after = first["sample"], last["sample"]
    if (not count(before["segment"])
            or any(before[key] != after[key] for key in (*PERIODIC_SEGMENT, "path"))
            or count(after["sampled_device_us"]) <= count(before["sampled_device_us"])):
        raise RunError("PERIODIC_TEMPLATE_SEGMENT_CHANGED: 统计必须取自同一灯板段和时钟")
    deltas = {key: count(after["counts"][key]) - count(before["counts"][key]) for key in PERIODIC_COUNTS}
    if any(value < 0 for value in deltas.values()) or sum(deltas[key] for key in PERIODIC_COUNTS[1:]) > deltas["mcu_admitted"]:
        raise RunError("PERIODIC_TEMPLATE_COUNTERS_INVALID: 统计段累计下降或输出超过接纳")
    return deltas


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


def template_application(command, args, boot):
    facts = command.get("device_result") or {}
    original = command.get("original_operation") or {}
    route = command.get("route") or {}
    sequence = count(command.get("command_sequence"))
    revision = count(command.get("runtime_source_revision"))
    operation = count(original.get("operation"))
    owner = count(route.get("owner_generation"))
    if (command.get("status") == "APPLIED" and command.get("device_applied") is True
            and command.get("fixture") is False and command.get("request_id") and command.get("command_id")
            and count(command.get("expires_at_unix_ms")) and facts.get("confirmed_applied") is True
            and facts.get("code") == 0 and facts.get("stage") == "applied"
            and route.get("kind") == args.route and str(route.get("uid", "")).upper() == args.uid
            and count(route.get("boot")) == count(original.get("boot")) == boot
            and owner and count(original.get("owner_generation")) == owner and operation and sequence and revision):
        return sequence, revision, (owner, operation)
    return None


def template_not_executed(error, args, boot, writer):
    error = error or {}
    if error.get("code") != "LED_DEVICE_BUSY" or error.get("retained_writer_id") != writer:
        return None
    record = (error.get("result") or {}).get("result") or {}
    proof = template_busy(record, args, boot)
    if proof and error.get("request_id"):
        return *proof, error["request_id"]
    return None


def template_busy(record, args, boot):
    proof = record.get("device_result") or {}
    route, op = record.get("route") or {}, record.get("original_operation") or {}
    sequence = count(record.get("command_sequence"))
    owner, operation = count(op.get("owner_generation")), count(op.get("operation"))
    if (record.get("status") == "NOT_EXECUTED" and record.get("device_accepted") is False
            and record.get("device_applied") is False and proof.get("code") == 1 and proof.get("stage") == "none"
            and route.get("kind") == args.route and str(route.get("uid", "")).upper() == args.uid
            and count(route.get("boot")) == count(op.get("boot")) == boot
            and owner == count(route.get("owner_generation")) and owner and operation and sequence
            and record.get("command_id") and count(record.get("expires_at_unix_ms"))):
        return sequence, (owner, operation)
    return None


def template_slot(settings, ordinal, *, keep_phase, alternate_colors=False):
    revision = dict(settings, period_ms=settings["period_ms"] + 1 + (ordinal - 1) % 32, keep_phase=keep_phase)
    if alternate_colors:
        color = [0, 255, 0] if ordinal % 2 else [255, 0, 0]
        revision.update(color=color, color2=color)
    return revision


def send_slot(studio, settings, instance, stream, slot, created, count, *, writer=None,
              settings_revision=None, alternate_colors=False):
    if stream:
        return studio.call("frame", dict(instance_id=instance, stream_id=stream, sequence=str(slot),
                                        created_at_unix_ms=str(created), rgb=pattern(slot)))
    revision = template_slot(settings, slot if alternate_colors else count,
                             keep_phase=True, alternate_colors=alternate_colors)
    reply = studio.call("update", dict(instance_id=instance, settings=revision, expected_writer_id=writer,
                                      settings_revision=settings_revision))
    return dict(period_ms=revision["period_ms"], color=revision["color"], color2=revision["color2"],
                command=reply.get("last_command"), response=reply.get("last_result"))


class TemplateRun:
    """Collect original outcomes on a separate worker while new slots are admitted."""

    def __init__(self, studio, args, opened, boot, totals, inputs, first_application):
        self.studio, self.args, self.boot = studio, args, boot
        self.totals, self.inputs = totals, inputs
        self.identity = state_identity(opened)
        self.scope = dict(instance_id=self.identity[1], expected_writer_id=opened["writer_id"])
        self.periodic = getattr(args, "periodic_template_admission", False)
        profile = (opened["selected"].get("led_profile") or {})
        self.can_recover = (self.periodic or
                            (args.route == "wireless" and profile.get("template_recovery") == TEMPLATE_RECOVERY_PROFILE))
        self.route = (opened.get("last_command") or {}).get("route") or {}
        self.settings_revision = (opened.get("driver_settings") or {}).get("revision")
        startup = (opened.get("last_result") or {}).get("result") or {}
        self.file_revision = count(startup.get("configured_file_revision"))
        self.pending, self.cancel, self.recovering = deque(), Event(), Event()
        self.phase_reset_pending = False
        self.requests, self.commands = set(), set()
        self.last_sequence, self.last_revision, first_operation = first_application
        self.last_operation = first_operation[1]
        self.owner_generation = first_operation[0]
        self.operations = {first_operation}
        self.last_admitted_sequence = self.last_sequence
        self.totals.update(host_admitted=0, host_queue_full=0, host_rate_limited=0, expired_before_admission=0,
                           expired_after_admission=0, admission_unconfirmed=0,
                           device_outcome_unknown=0,
                           outcome_readback_unconfirmed=0, unresolved_on_exit=0,
                           recovery_paused_locally=0, recovery_paused_before_admission=0,
                           recovery_paused_after_admission=0, recoveries_verified=0)
        self.unknown_key = "mcu_admission_unconfirmed" if self.periodic else "application_unconfirmed"
        self.baseline = None
        if self.periodic:
            self.totals.update(mcu_admitted=0, mcu_admitted_from_snapshot=0, mcu_admission_unconfirmed=0)
            self.totals.update(host_slot_expired_before_admission=0, host_slot_expired_after_admission=0)
            self.totals["device_stale_rejected"] = 0
        else:
            self.totals.update(mcu_admitted_lower_bound=0, phase_resets_confirmed=0)

    def __enter__(self):
        self.cancel.clear()
        self.reader = ThreadPoolExecutor(max_workers=1)
        return self

    def __exit__(self, *_):
        self.cancel.set()
        self.reader.shutdown(cancel_futures=True)
        for slot, admission, _ in self.pending:
            self.totals[self.unknown_key] += 1
            self.totals["unresolved_on_exit"] += 1
            write_line(self.inputs, {**slot, "event": "unresolved", "admission": admission})
        self.inputs.flush()

    def submit(self, record, settings, *, send_until_ns=None):
        if self.recovering.is_set():
            self.totals["recovery_paused_locally"] += 1
            write_line(self.inputs, {**record, "event": "recovery_paused"})
            return
        revision = template_slot(settings, record["source_slot"], keep_phase=not self.periodic,
                                 alternate_colors=getattr(self.args, "alternate_template_colors", False))
        deadline = record["expires_at_unix_ms"]
        slot = {**record, "period_ms": revision["period_ms"], "color": revision["color"], "color2": revision["color2"]}
        before = time.monotonic_ns()
        if send_until_ns is not None and before >= send_until_ns:
            self.totals["source_dispatch_expired"] += 1
            write_line(self.inputs, {**slot, "event": "source_not_submitted", "reason": "send_window_elapsed"})
            return
        if send_until_ns is not None:
            slot["source_http_started_at_unix_ms"] = time.time_ns() // 1_000_000
        try:
            request = {**self.scope, "settings": revision, "source_slot": slot["source_slot"],
                       "expires_at_unix_ms": deadline}
            if self.periodic:
                request["periodic"] = True
                if "scheduled_at_unix_ms" in slot and not slot.get("warmup"):
                    request["scheduled_at_unix_ms"] = slot["scheduled_at_unix_ms"]
            value = self.studio.call("template-submit", request)
        except RunError as error:
            write_line(self.inputs, {**slot, "event": "admission_error", "error": str(error), "detail": error.detail})
            if (error.detail or {}).get("code") == "COMMAND_EXPIRED":
                self.totals["expired_before_admission"] += 1
                return
            self.totals["admission_unconfirmed"] += 1
            raise
        write_line(self.inputs, {**slot, "event": "admission", "receipt": value,
                                 "local_call_ns": time.monotonic_ns() - before})
        request, command = value.get("request_id"), value.get("command_id")
        response = value.get("response") or {}
        body = response.get("result") or {}
        reason = body.get("reason") or value.get("reason")
        status = value.get("status")
        if (not request or request in self.requests or (command and command in self.commands)
                or value.get("fixture") is not False or value.get("expires_at_unix_ms") != deadline):
            self.totals["admission_unconfirmed"] += 1
            raise RunError("TEMPLATE_QUEUE_RECEIPT_MISMATCH: 接纳回执的原号或期限无效", value)
        self.requests.add(request)
        if command:
            self.commands.add(command)
        if self.periodic and not slot.get("warmup") and self._host_slot_expired(value, body, host_admitted=False):
            self.totals["host_slot_expired_before_admission"] += 1
            return
        not_admitted = (body.get("device_accepted") is False and body.get("device_applied") is False
                        if not self.periodic else body.get("mcu_admitted") is not True and not body.get("original_operation"))
        if status == "NOT_EXECUTED" and body.get("host_admitted") is False and not_admitted:
            if reason == "LED_TEMPLATE_QUEUE_FULL":
                self.totals["host_queue_full"] += 1
                return
            if reason == "COMMAND_EXPIRED":
                self.totals["expired_before_admission"] += 1
                return
            if self._recovery_paused(body):
                self.totals["recovery_paused_before_admission"] += 1
                return
        error_code = (response.get("error") or {}).get("code")
        if status == "REJECTED" and error_code == "COMMAND_EXPIRED":
            self.totals["expired_before_admission"] += 1
            return
        if (self.periodic and not slot.get("warmup") and status == "REJECTED"
                and reason == error_code == "LED_SETTINGS_RATE_LIMIT" and command is None
                and value.get("device_applied") is None and response.get("result") is None
                and response.get("schema") == "finnox.device.response/1"
                and response.get("status") == status and response.get("request_id") == request):
            # A service rejection without a command id never reached the lamp.
            self.totals["host_rate_limited"] += 1
            return
        sequence = count(body.get("command_sequence"))
        valid_order = (self.periodic or (body.get("template_delivery") == "scheduled" and bool(sequence)))
        if (status != "ACCEPTED" or body.get("host_admitted") is not True or not command
                or not valid_order or count(body.get("expires_at_unix_ms")) != deadline
                or (sequence and sequence <= self.last_admitted_sequence) or value.get("device_applied") is True
                or body.get("mcu_admitted") is True):
            self.totals["admission_unconfirmed"] += 1
            raise RunError("TEMPLATE_ADMISSION_UNCONFIRMED: 未取得唯一原号的 HOST 接纳事实", value)
        if sequence:
            self.last_admitted_sequence = sequence
        self.totals["host_admitted"] += 1
        self.pending.append((slot, value, self.reader.submit(self._read, value)))

    def _read(self, admission):
        command, deadline = admission["command_id"], admission["expires_at_unix_ms"]
        path = "template-result?" + urlencode({**self.scope, "command_id": command})
        until = time.monotonic() + max(0, deadline / 1000 - time.time()) + .4
        recovery_expiry = None
        while not self.cancel.is_set():
            result = self.studio.call(path)
            recovery = ((result.get("response") or {}).get("result") or {}).get("recovery") or {}
            if self.can_recover and not self.periodic and recovery.get("state") == "pending":
                self.recovering.set()
                expiry = count(recovery.get("expires_at_unix_ms"))
                if (not expiry or result.get("status") not in ("ACCEPTED", "PENDING")
                        or recovery.get("command_id") != command or result.get("device_applied") is not None
                        or recovery_expiry not in (None, expiry)
                        or any(result.get(key) != admission[key] for key in ("request_id", "command_id", "expires_at_unix_ms"))):
                    raise RunError("TEMPLATE_RECOVERY_MISMATCH: 核验状态与原接纳回执不一致", result)
                if recovery_expiry is None:
                    recovery_expiry = expiry
                    until = min(time.monotonic() + max(0, expiry / 1000 - time.time()) + .4,
                                until + TEMPLATE_RECOVERY_READ_MS / 1000)
            elif (self.can_recover and result.get("status") == "OUTCOME_UNKNOWN"
                  or self.periodic and self._terminal_stale(result)):
                self.recovering.set()
            if result.get("status") not in ("ACCEPTED", "PENDING"):
                return result
            if time.monotonic() >= until:
                break
            self.cancel.wait(.01)
        raise RunError("TEMPLATE_RESULT_UNCONFIRMED: 缓存中尚无原命令终态")

    def collect(self, *, wait=False):
        while self.pending and (wait or self.pending[0][2].done()):
            slot, admission, future = self.pending.popleft()
            read_returned = False
            try:
                result = future.result()
                read_returned = True
                write_line(self.inputs, {**slot, "event": "outcome", "receipt": result})
                self._record_outcome(slot, admission, result)
            except RunError as error:
                if not isinstance(error, PeriodicTemplateRejected):
                    self.totals[self.unknown_key] += 1
                if not read_returned:
                    self.totals["outcome_readback_unconfirmed"] += 1
                write_line(self.inputs, {**slot, "event": "outcome_error", "admission": admission,
                                         "error": str(error), "detail": error.detail})
                raise

    def _recovery_paused(self, body):
        return (self.can_recover and body.get("status") == "NOT_EXECUTED"
                and body.get("reason") == "LED_TEMPLATE_RECOVERY_PAUSED"
                and (body.get("mcu_admitted") is not True if self.periodic else
                     body.get("device_accepted") is False and body.get("device_applied") is False)
                and body.get("original_operation") is None)

    def _host_slot_expired(self, receipt, body, *, host_admitted):
        response = receipt.get("response") or {}
        status = receipt.get("status")
        if ((receipt.get("service_instance"), receipt.get("instance_id")) != self.identity
                or receipt.get("device_applied") is not None
                or response.get("schema") != "finnox.device.response/1"
                or body.get("original_operation") is not None or body.get("mcu_admitted") is True
                or body.get("device_accepted") is True or body.get("device_applied") is True):
            return False
        if not host_admitted and response.get("request_id") != receipt["request_id"]:
            return False
        if status == "REJECTED" and not host_admitted:
            error = response.get("error") or {}
            return (response.get("status") == status and receipt.get("command_id") is None
                    and response.get("result") is None
                    and (error.get("code") == HOST_SLOT_EXPIRED or
                         (error.get("code") == "OPERATION_REJECTED" and error.get("message") == HOST_SLOT_EXPIRED)))
        # The query's envelope has its own request ID. The SDK binds the
        # receipt to the original request, and the body must name that command.
        return (status == body.get("status") == "NOT_EXECUTED" and response.get("status") == "COMPLETED"
                and receipt.get("reason") == body.get("reason") == HOST_SLOT_EXPIRED
                and body.get("host_admitted") is host_admitted
                and body.get("instance_id") == self.identity[1]
                and bool(body.get("command_id")) and body["command_id"] == receipt.get("command_id")
                and count(body.get("expires_at_unix_ms")) == receipt.get("expires_at_unix_ms"))

    def _record_outcome(self, slot, admission, result):
        if self.periodic:
            self._record_periodic(slot, admission, result)
            return
        before = (admission.get("response") or {}).get("result") or {}
        body = (result.get("response") or {}).get("result") or {}
        sequence = count(body.get("command_sequence"))
        route = body.get("route") or {}
        if (any(result.get(key) != admission.get(key) for key in ("request_id", "command_id", "expires_at_unix_ms"))
                or result.get("fixture") is not False or body.get("host_admitted") is not True
                or body.get("template_delivery") != "scheduled" or result.get("status") != body.get("status")
                or count(body.get("expires_at_unix_ms")) != result["expires_at_unix_ms"]
                or route.get("kind") != self.args.route or str(route.get("uid", "")).upper() != self.args.uid
                or count(route.get("boot")) != self.boot or count(route.get("owner_generation")) != self.owner_generation
                or not sequence or sequence != count(before.get("command_sequence")) or sequence <= self.last_sequence):
            raise RunError("TEMPLATE_RESULT_MISMATCH: 原结果与接纳或已确认序号不符", result)
        command = {**body, "request_id": result["request_id"], "fixture": False}
        applied = template_application(command, self.args, self.boot)
        busy = template_busy(command, self.args, self.boot) if body.get("reason") == "LED_DEVICE_BUSY" else None
        expired = (result.get("status") == "NOT_EXECUTED" and body.get("reason") == "COMMAND_EXPIRED"
                   and body.get("device_accepted") is False and body.get("device_applied") is False)
        if applied and applied[1] > self.last_revision and applied[2] not in self.operations:
            if self.phase_reset_pending:
                if (body.get("template_phase_reset") is not True
                        or count(body.get("previous_runtime_source_revision")) != self.last_revision):
                    raise RunError("TEMPLATE_RESULT_MISMATCH: 恢复后的模板起始修订或相位不符", result)
                self.phase_reset_pending = False
                self.totals["phase_resets_confirmed"] += 1
            self.last_revision = applied[1]
            self.operations.add(applied[2])
            self.totals["device_applied"] += 1
            self.totals["mcu_admitted_lower_bound"] += 1
        elif busy and busy[1] not in self.operations:
            self.operations.add(busy[1])
            self.totals["device_not_executed"] += 1
        elif expired:
            self.totals["expired_after_admission"] += 1
        elif self._recovery_paused(body):
            self.totals["recovery_paused_after_admission"] += 1
        elif result["status"] == "OUTCOME_UNKNOWN":
            origin = body.get("original_operation") or {}
            operation = count(origin.get("operation"))
            key = (self.owner_generation, operation)
            if (body.get("kind") != "effect_set" or result.get("device_applied") is not None
                    or body.get("device_applied") is not None or not operation or key in self.operations
                    or count(origin.get("boot")) != self.boot
                    or count(origin.get("owner_generation")) != self.owner_generation):
                raise RunError("TEMPLATE_RESULT_MISMATCH: 模板未知结果缺少本场原设备命令", result)
            self.operations.add(key)
            self.totals["device_outcome_unknown"] += 1
            if body.get("device_accepted") is True:
                self.totals["mcu_admitted_lower_bound"] += 1
            self._continue_after_unknown(slot, body, result)
            self.totals["application_unconfirmed"] += 1
        else:
            raise RunError("TEMPLATE_RESULT_UNCONFIRMED: 无法确认本槽应用、忙碌或安全过期", result)
        self.last_sequence = sequence

    def _record_periodic(self, slot, admission, result):
        before = (admission.get("response") or {}).get("result") or {}
        body = (result.get("response") or {}).get("result") or {}
        sequence = count(body.get("command_sequence"))
        original = body.get("original_operation") or {}
        operation = count(original.get("operation"))
        key = (self.owner_generation, operation)
        status, reason = result.get("status"), body.get("reason") or result.get("reason")
        if (any(result.get(name) != admission.get(name) for name in ("request_id", "command_id", "expires_at_unix_ms"))
                or result.get("fixture") is not False or status != body.get("status") or body.get("host_admitted") is not True
                or count(body.get("expires_at_unix_ms")) != result["expires_at_unix_ms"]
                or sequence != count(before.get("command_sequence"))
                or (sequence and sequence <= self.last_sequence)):
            raise RunError("PERIODIC_TEMPLATE_RESULT_MISMATCH: 结果与原请求、序号或期限不符", result)
        known_original = (0 < (operation or 0) <= 0xffffffff and key not in self.operations
                          and count(original.get("boot")) == self.boot
                          and count(original.get("owner_generation")) == self.owner_generation)
        next_revision = self.last_revision % 0xffffffff + 1
        if status == "COMPLETED":
            revision = count(body.get("admitted_runtime_revision"))
            if (not known_original or revision != next_revision or body.get("completion_scope") != "mcu_admission"
                    or count(body.get("previous_runtime_source_revision")) != self.last_revision
                    or body.get("mcu_admitted") is not True or body.get("device_applied") is not None
                    or result.get("device_applied") is not None or body.get("physical_output_verified") is not False):
                raise RunError("PERIODIC_TEMPLATE_ADMISSION_UNPROVEN: 缺少本笔 MCU 接纳证明", result)
            self.totals["mcu_admitted"] += 1
            self._adopt_periodic(revision, key)
            if slot.get("warmup") and self.file_revision is None:
                self.file_revision = count(body.get("configured_file_revision"))
        elif stale := self._terminal_stale(result):
            response = result.get("response") or {}
            if (not known_original or original.get("opcode") != 130 or body.get("kind") != "template_admission"
                    or response.get("schema") != "finnox.device.response/1" or response.get("status") != "COMPLETED"
                    or body.get("command_id") != result["command_id"]
                    or (result.get("service_instance"), result.get("instance_id")) != self.identity
                    or body.get("instance_id") != self.identity[1] or body.get("route") != self.route
                    or body.get("mcu_admitted") is not False or body.get("admitted_runtime_revision") is not None
                    or body.get("device_applied") is not None or result.get("device_applied") is not None
                    or stale.get("confirmed_applied") is not False or stale.get("physical_output_verified") is not False):
                raise RunError("PERIODIC_TEMPLATE_ADMISSION_UNPROVEN: 过时回执与原灯板写入不匹配", result)
            self.operations.add(key)
            self.totals["device_not_executed"] += 1
            self.totals["device_stale_rejected"] += 1
            self._continue_after_periodic_stale(slot, body, result, stale, next_revision)
        elif status == "NOT_EXECUTED" and body.get("mcu_admitted") is not True and (not original or known_original):
            if reason == HOST_SLOT_EXPIRED:
                if slot.get("warmup") or not self._host_slot_expired(result, body, host_admitted=True):
                    raise RunError("PERIODIC_TEMPLATE_ADMISSION_UNPROVEN: 无法核验本槽在 HOST 过期前未提交", result)
                self.totals["host_slot_expired_after_admission"] += 1
            elif reason == "COMMAND_EXPIRED":
                self.totals["expired_after_admission"] += 1
            elif self._recovery_paused(body):
                self.totals["recovery_paused_after_admission"] += 1
            else:
                self.totals["device_not_executed"] += 1
            if known_original:
                self.operations.add(key)
        elif status == "OUTCOME_UNKNOWN" and known_original and body.get("mcu_admitted") is not True:
            self.totals["device_outcome_unknown"] += 1
            self._recover_periodic(slot, result, next_revision, key)
        else:
            raise RunError("PERIODIC_TEMPLATE_ADMISSION_UNPROVEN: 本笔 MCU 接纳结果未确认", result)
        if sequence:
            self.last_sequence = sequence

    @staticmethod
    def _terminal_stale(receipt):
        body = (receipt.get("response") or {}).get("result") or {}
        result = body.get("device_result") or {}
        if receipt.get("status") == "FAILED" and (result.get("code"), result.get("stage")) == (3, "terminal"):
            return result
        return None

    def _continue_after_periodic_stale(self, slot, body, result, stale, next_revision):
        detail = count(stale.get("detail"))
        reason = PERIODIC_STALE_DETAIL.get(detail, "unspecified_stale")
        proof = {"receipt": result, "stale_reason": reason}
        try:
            if self.baseline is None:
                raise RunError("PERIODIC_TEMPLATE_WARMUP_REJECTED: 灯板拒绝了预热模板")
            if detail == 1:
                raise RunError("PERIODIC_TEMPLATE_RENDERER_LOST: 灯板没有活动模板渲染器")

            snapshot = proof["statistics"] = self._statistics()
            if any(snapshot["sample"][name] != self.baseline["sample"][name] for name in ("session", "segment")):
                raise RunError("PERIODIC_TEMPLATE_SESSION_CHANGED: 灯板的模板业务段或会话已变化")
            if snapshot["sample"].get("open") is not True:
                raise RunError("PERIODIC_TEMPLATE_SESSION_CLOSED: 灯板原模板业务段已关闭")
            deltas = periodic_deltas(self.baseline, snapshot)
            if detail not in (2, 3):
                raise RunError("PERIODIC_TEMPLATE_STALE_UNSPECIFIED: 灯板拒绝了原槽，过时原因未细分")

            read = (snapshot["receipt"].get("response") or {}).get("result") or {}
            latest = snapshot["sample"]["last_admitted"]
            if (count(stale.get("active_revision")) != self.last_revision
                    or count((read.get("device_result") or {}).get("active_revision")) != self.last_revision
                    or count(body.get("previous_runtime_source_revision")) != self.last_revision
                    or count(body.get("desired_runtime_revision")) != next_revision
                    or count(latest.get("runtime_revision")) != self.last_revision
                    or count(latest.get("operation")) != self.last_operation
                    or deltas["mcu_admitted"] != self.totals["mcu_admitted"] + self.totals["mcu_admitted_from_snapshot"]):
                raise RunError("PERIODIC_TEMPLATE_REVISION_CHANGED: 原渲染修订无法核验")
            if read.get("route") != self.route:
                raise RunError("PERIODIC_TEMPLATE_ROUTE_CHANGED: 灯板读回的控制路径已变化")
            received = count(body.get("received_at_unix_ms"))
            submitted = count(read.get("submitted_at_unix_ms"))
            if not received or not submitted or submitted < received:
                raise RunError("PERIODIC_TEMPLATE_SCOPE_UNPROVEN: 缺少拒绝后的灯板读回")

            state = proof["state"] = self.studio.call("status")
            check_target(state, self.args, self.identity)
            writer = self.scope["expected_writer_id"]
            if state.get("writer_id") != writer or (led_state(state).get("writer") or {}).get("writer_id") != writer:
                raise RunError("PERIODIC_TEMPLATE_WRITER_CHANGED: 原模板控制权已变化")
            if (not self.settings_revision or state["driver_settings"]["revision"] != self.settings_revision
                    or not self.file_revision or count(body.get("configured_file_revision")) != self.file_revision):
                raise RunError("PERIODIC_TEMPLATE_SETTINGS_CHANGED: 原驱动设置或灯板配置无法核验")
            check_active(state, self.args, writer, None)
        except RunError as error:
            if error.detail is not None:
                proof["continuation_error"] = error.detail
            raise PeriodicTemplateRejected(str(error), proof) from None
        write_line(self.inputs, {**slot, "event": "device_rejection_verified", **proof})
        self.recovering.clear()

    def _adopt_periodic(self, revision, key):
        self.last_revision = revision
        self.last_operation = key[1]
        self.operations.add(key)

    def _statistics(self):
        return periodic_statistics(self.studio, self.args, self.identity, self.boot, owner=self.owner_generation,
                                   writer=self.scope["expected_writer_id"])

    def _recover_periodic(self, slot, result, revision, key):
        if self.baseline is None:
            raise RunError("PERIODIC_TEMPLATE_CONTINUATION_UNPROVEN: 预热原号接纳未知", result)
        snapshot = self._statistics()
        periodic_deltas(self.baseline, snapshot)
        latest = snapshot["sample"]["last_admitted"] or {}
        if count(latest.get("operation")) != key[1] or count(latest.get("runtime_revision")) != revision:
            raise RunError("PERIODIC_TEMPLATE_CONTINUATION_UNPROVEN: 最新统计无法证明本笔接纳", result)
        state = self.studio.call("status")
        check_target(state, self.args, self.identity)
        check_active(state, self.args, self.scope["expected_writer_id"], None)
        self.totals["mcu_admitted_from_snapshot"] += 1
        self.totals["recoveries_verified"] += 1
        self._adopt_periodic(revision, key)
        write_line(self.inputs, {**slot, "event": "recovery_verified", "receipt": result, "snapshot": snapshot})
        self.recovering.clear()

    def prime_periodic(self, settings, events, report):
        now = time.time_ns() // 1_000_000
        self.submit(dict(source_slot=0, warmup=True, created_at_unix_ms=now,
                         expires_at_unix_ms=now + TEMPLATE_DEADLINE_MS), settings)
        self.collect(wait=True)
        if self.totals["host_admitted"] != 1 or self.totals["mcu_admitted"] != 1:
            raise RunError("PERIODIC_TEMPLATE_WARMUP_UNCONFIRMED: 预热模板缺少原号接纳")
        until = time.monotonic() + 2
        statistics = report.setdefault("periodic_template_statistics", {})
        while True:
            snapshot = self._statistics()
            raw = snapshot["sample"]
            shown = raw["last_electrical_output"] or {}
            if (tuple(count(raw["counts"][key]) for key in PERIODIC_COUNTS) == (1, 0, 1)
                    and count(shown.get("operation")) == self.last_operation
                    and count(shown.get("runtime_revision")) == self.last_revision):
                statistics["before"] = self.baseline = snapshot
                self.totals["host_admitted"] = self.totals["mcu_admitted"] = 0
                write_line(events, dict(event="periodic_template_baseline", evidence=snapshot))
                return
            if time.monotonic() >= until:
                raise RunError("PERIODIC_TEMPLATE_WARMUP_UNCONFIRMED: 预热未取得同一原号电气输出", snapshot)
            time.sleep(.04)

    def finish_periodic(self, events, report):
        statistics = report["periodic_template_statistics"]
        try:
            statistics["after"] = self._statistics()
            deltas = statistics["delta"] = periodic_deltas(self.baseline, statistics["after"])
            statistics["mcu_receipts_match"] = (
                deltas["mcu_admitted"] == self.totals["mcu_admitted"] + self.totals["mcu_admitted_from_snapshot"])
            write_line(events, dict(event="periodic_template_final", evidence=statistics["after"], delta=deltas))
        except RunError as error:
            statistics["error"] = str(error)
            if error.detail:
                statistics["error_detail"] = error.detail

    def _continue_after_unknown(self, slot, body, result):
        recovery = body.get("recovery") or {}
        route = body["route"]
        host = route.get("host") or {}
        original = body["original_operation"]
        outcome = body.get("device_result") or {}
        previous, desired = (count(body.get(field)) for field in
                             ("previous_runtime_source_revision", "desired_runtime_revision"))
        revision = count(recovery.get("verified_runtime_source_revision"))
        if (not self.can_recover or recovery.get("state") != "ready"
                or recovery.get("command_id") != result["command_id"] or recovery.get("phase_reset_required") is not True
                or body.get("instance_id") != self.identity[1]
                or (outcome.get("code"), outcome.get("stage"), outcome.get("detail")) != (13, "unknown", 9)
                or route != self.route or not all(count(host.get(field)) for field in
                                                 ("binding_generation", "rf_peer_epoch", "network_id", "boot"))
                or count(host.get("rf_peer_epoch")) != self.owner_generation or original.get("opcode") != 130
                or previous != self.last_revision or desired != (previous % 0xffffffff) + 1
                or revision not in (previous, desired) or not self._verified_recovery_reads(recovery, original, revision, desired)):
            raise RunError("TEMPLATE_CONTINUATION_UNPROVEN: 本路径未证明同控制权与设备修订可以继续", result)
        state = self.studio.call("status")
        check_target(state, self.args, self.identity)
        check_active(state, self.args, self.scope["expected_writer_id"], None)
        if state["selected"]["led_profile"].get("template_recovery") != TEMPLATE_RECOVERY_PROFILE:
            raise RunError("TEMPLATE_CONTINUATION_UNPROVEN: 当前路径不再提供模板恢复能力", result)
        self.last_revision = revision
        self.phase_reset_pending = True
        self.totals["recoveries_verified"] += 1
        write_line(self.inputs, {**slot, "event": "recovery_verified", "receipt": result})
        self.recovering.clear()

    def _verified_recovery_reads(self, recovery, original, revision, desired):
        evidence = recovery.get("evidence") or {}
        operations = {count(original["operation"])}
        for name in ("original_query", "active_settings", "status"):
            read = evidence.get(name) or {}
            op = read.get("original_operation") or {}
            result = read.get("device_result") or {}
            operation = count(op.get("operation"))
            applied = result.get("code") == 0 and result.get("stage") == "applied" and result.get("confirmed_applied") is True
            original_unknown = name == "original_query" and result.get("code") == 13 and result.get("stage") == "unknown"
            if (not operation or operation in operations or op.get("opcode") != 130
                    or count(op.get("boot")) != self.boot or count(op.get("owner_generation")) != self.owner_generation
                    or not (applied or original_unknown) or (name == "original_query" and applied and revision != desired)):
                return False
            operations.add(operation)
        return True


class PeriodicSource:
    """Generate on the source clock and keep only the current unsent slot."""

    def __init__(self, begin_ns, begin_utc_ms, end_ns, period_ns, inputs):
        self.begin_ns, self.begin_utc_ms, self.end_ns = begin_ns, begin_utc_ms, end_ns
        self.period_ns, self.inputs = period_ns, inputs
        self.cancel, self.ready, self.lock = Event(), Event(), Lock()
        self.thread = Thread(target=self._tick, name="led-template-source")
        self.slot = self.generated = self.discarded = 0
        self.current, self.stopped_ns = None, None
        self.dropped = []

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.finish()

    def _tick(self):
        while not self.cancel.is_set() and (now := time.monotonic_ns()) < self.end_ns:
            slot = 1 + (now - self.begin_ns) // self.period_ns
            if slot > self.slot:
                planned_ms = self.begin_utc_ms + (slot - 1) * self.period_ns // 1_000_000
                record = dict(source_slot=slot, scheduled_at_unix_ms=planned_ms,
                              created_at_unix_ms=time.time_ns() // 1_000_000,
                              lateness_ns=now - (self.begin_ns + (slot - 1) * self.period_ns),
                              expires_at_unix_ms=planned_ms + TEMPLATE_DEADLINE_MS)
                with self.lock:
                    self._missing(self.slot + 1, slot - 1)
                    self._discard("consumer_busy")
                    self.current = record
                    self.slot = slot
                    self.generated += 1
                    self.ready.set()
            wake = min(self.end_ns, self.begin_ns + slot * self.period_ns)
            self.cancel.wait(max(0, wake - time.monotonic_ns()) / 1_000_000_000)

    def _missing(self, first, last):
        if first <= last:
            self.dropped.append(dict(event="source_not_generated", first_source_slot=first, last_source_slot=last,
                                     first_scheduled_at_unix_ms=self.begin_utc_ms + (first - 1) * self.period_ns // 1_000_000,
                                     count=last - first + 1))

    def _discard(self, reason):
        if self.current is not None:
            self.dropped.append({**self.current, "event": "source_not_submitted", "reason": reason})
            self.current = None
            self.discarded += 1

    def take(self):
        with self.lock:
            record, dropped = self.current, self.dropped
            self.current, self.dropped = None, []
            self.ready.clear()
        return record, dropped

    def send_until(self, record):
        return min(self.end_ns, self.begin_ns + record["source_slot"] * self.period_ns)

    def finish(self):
        if self.stopped_ns is not None:
            return
        self.stopped_ns = min(time.monotonic_ns(), self.end_ns)
        self.cancel.set()
        self.thread.join()
        planned = (self.stopped_ns - self.begin_ns + self.period_ns - 1) // self.period_ns
        self._missing(self.slot + 1, planned)
        self._discard("source_ended")
        for row in self.dropped:
            write_line(self.inputs, row)
        self.dropped.clear()


class PeriodicInputJournal:
    """Write ordered raw input evidence off the periodic submission path."""

    def __init__(self, output):
        self.output, self.queue, self.error = output, Queue(maxsize=1024), None
        self.thread = Thread(target=self._write, name="led-template-journal")

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, error_type, *_):
        self.queue.put(None)
        self.thread.join()
        if error_type is None and self.error:
            raise RunError(f"TEMPLATE_JOURNAL_FAILED: {self.error}")

    def write(self, line):
        if self.error:
            raise RunError(f"TEMPLATE_JOURNAL_FAILED: {self.error}")
        try:
            self.queue.put_nowait(line)
        except Full:
            raise RunError("TEMPLATE_JOURNAL_BACKLOG: 原始证据写入积压") from None

    def flush(self):
        self.write("")

    def _write(self):
        lines = 0
        while (line := self.queue.get()) is not None:
            if self.error:
                continue
            try:
                if line:
                    self.output.write(line)
                    lines += 1
                if not line or lines >= 256:
                    self.output.flush()
                    lines = 0
            except OSError as error:
                self.error = error
        if not self.error:
            try:
                self.output.flush()
            except OSError as error:
                self.error = error


def run_window(studio, args, opened, baseline, settings, events, inputs, report):
    identity = state_identity(opened)
    writer = opened.get("writer_id")
    stream = led_state(opened).get("stream_id")
    if not writer or (args.mode == "frame" and not stream):
        raise RunError("NO_WRITER: 当前业务缺少原控制权或画面流编号")
    check_active(opened, args, writer, stream)
    report["window"] = {"target_seconds": args.seconds, "elapsed_seconds": 0.0}
    totals = report["source"] = {"scheduled": args.fps * args.seconds, "generated": 0}
    periodic = getattr(args, "periodic_template_admission", False)
    if periodic and stream:
        raise RunError("PERIODIC_TEMPLATE_MODE_MISMATCH: 周期模板需要已运行的独立灯效模式")
    if stream:
        totals.update(locally_queued=0, locally_skipped=0)
    elif periodic:
        totals["device_not_executed"] = 0
    else:
        totals.update(device_applied=0, device_not_executed=0, application_unconfirmed=0)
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
    if stream:
        keep_frame_samples(take_frame_samples("before"))
    times = set()
    missed_output_samples = recovered_status_reads = 0
    first_output = last_output = first_link = last_link = None
    last_application = None
    original_operations = set()
    queue_run = None
    if not stream:
        last_application = template_application(opened.get("last_command") or {}, args, boot)
        if last_application is None:
            raise RunError("TEMPLATE_RESULT_UNCONFIRMED: 首次模板缺少本路径的设备应用证据")
        original_operations.add(last_application[2])
        if getattr(args, "template_queue", False) or periodic:
            queue_run = TemplateRun(studio, args, opened, boot, totals, inputs, last_application)
            if periodic:
                with queue_run:
                    queue_run.prime_periodic(settings, events, report)
                events.flush()

    last_minute = 0
    def observe(minute=None):
        with journal_read(events, "running", args, identity=identity, boot=boot, writer=writer) as record:
            state = record["state"] = studio.call("status")
            check_target(state, args, identity)
            if check_active(state, args, writer, stream, allow_recovery=bool(queue_run and queue_run.can_recover)):
                return state, None, None
            evidence = sample(studio, state, args, running=True, periodic_frame=bool(stream), record=record)
            if device_stamp(evidence["status"])[0] != boot:
                raise RunError("DEVICE_REBOOTED: 灯板启动代改变")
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
        if evidence is None:
            write_line(events, measurement(state, None, "recovery_pending"))
            events.flush()
            return state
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

    # Device queries can wait behind the product driver. Poll on one
    # separate worker and never catch up old producer slots.
    driver = opened["driver_settings"]
    period = 1000 * driver["effective"]["period_us"]
    slot = last_sdk = 0
    original_requests = set()
    begin = time.monotonic_ns()
    begin_utc_ms = time.time_ns() // 1_000_000
    end = begin + args.seconds * 1_000_000_000
    journal = pacer = None
    if periodic:
        inputs = queue_run.inputs = journal = PeriodicInputJournal(inputs)
        pacer = PeriodicSource(begin, begin_utc_ms, end, period, inputs)
        totals["source_dispatch_expired"] = 0
    next_sample = begin
    pending = None
    try:
        with (journal or nullcontext(), ThreadPoolExecutor(max_workers=1) as observer,
              queue_run or nullcontext(), pacer or nullcontext()):
            while (now := time.monotonic_ns()) < end:
                if queue_run:
                    queue_run.collect()
                if pending is not None and pending.done():
                    log_sample(pending.result())
                    pending = None
                if now >= next_sample and pending is None:
                    minute = (now - begin) // 60_000_000_000
                    stage = f"minute-{minute}" if stream and minute and minute != last_minute else None
                    last_minute = minute
                    pending = observer.submit(observe, stage)
                    next_sample = now + SAMPLE_NS
                if pacer:
                    record, dropped = pacer.take()
                    try:
                        if record:
                            queue_run.submit(record, settings, send_until_ns=pacer.send_until(record))
                    finally:
                        for row in dropped:
                            write_line(inputs, row)
                    pacer.ready.wait(max(0, min(end - time.monotonic_ns(), period)) / 1_000_000_000)
                    continue
                if queue_run:
                    now = time.monotonic_ns()
                    if now >= end:
                        break
                current_slot = 1 + (now - begin) // period
                if current_slot > slot:
                    slot = current_slot
                    created = time.time_ns() // 1_000_000
                    record = dict(source_slot=slot, created_at_unix_ms=created,
                                  lateness_ns=now - (begin + (slot - 1) * period))
                    if stream:
                        record["expires_at_unix_ms"] = created + 200
                    totals["generated"] += 1
                    if queue_run:
                        planned = begin_utc_ms + (slot - 1) * period // 1_000_000
                        record.update(scheduled_at_unix_ms=planned, expires_at_unix_ms=planned + TEMPLATE_DEADLINE_MS)
                        queue_run.submit(record, settings)
                    else:
                        try:
                            reply = send_slot(studio, settings, identity[1], stream, slot, created,
                                              totals["generated"], writer=writer, settings_revision=driver["revision"],
                                              alternate_colors=getattr(args, "alternate_template_colors", False))
                        except RunError as error:
                            busy = None if stream else template_not_executed(error.detail, args, boot, writer)
                            if (not busy or busy[0] <= last_application[0]
                                    or busy[1] in original_operations or busy[2] in original_requests):
                                write_line(inputs, {**record, "error": str(error), "detail": error.detail})
                                raise
                            last_application = (busy[0], last_application[1], busy[1])
                            original_operations.add(busy[1])
                            original_requests.add(busy[2])
                            totals["device_not_executed"] += 1
                            write_line(inputs, {**record, "device_status": "NOT_EXECUTED", "detail": error.detail,
                                                "local_call_ns": time.monotonic_ns() - now})
                            reply = None
                        if reply is not None:
                            write_line(inputs, {**record, "receipt": reply,
                                                "local_call_ns": time.monotonic_ns() - now})
                        if reply is not None and not stream:
                            command = reply.get("command") or {}
                            original = command.get("request_id")
                            if not original or original in original_requests:
                                raise RunError("TEMPLATE_RESULT_MISMATCH: 模板请求缺少唯一原号")
                            original_requests.add(original)
                            applied = template_application(command, args, boot)
                            if (applied and applied[0] > last_application[0] and applied[1] > last_application[1]
                                    and applied[2] not in original_operations):
                                last_application = applied
                                original_operations.add(applied[2])
                                totals["device_applied"] += 1
                            else:
                                totals["application_unconfirmed"] += 1
                        elif reply is not None and reply.get("accepted") is True:
                            sdk_sequence = count(reply.get("sequence"))
                            if (sdk_sequence is None or sdk_sequence <= last_sdk
                                    or str(slot) != reply.get("input_sequence")):
                                raise RunError("FRAME_SEQUENCE_MISMATCH: Studio 回执与原画面不匹配")
                            last_sdk = sdk_sequence
                            totals["locally_queued"] += 1
                        elif reply is not None:
                            totals["locally_skipped"] += 1
                    if totals["generated"] % 256 == 0:
                        inputs.flush()
                wake = min(end, now + 50_000_000, begin + slot * period)
                time.sleep(max(0, wake - time.monotonic_ns()) / 1_000_000_000)
            if pacer:
                pacer.finish()
            if queue_run:
                queue_run.collect(wait=True)
                report["window"]["result_drain_seconds"] = round(max(0, time.monotonic_ns() - end) / 1e9, 6)
            if pending is not None:
                log_sample(pending.result())
            if stream:
                keep_frame_samples(take_frame_samples("after"))
            final = log_sample(observe())
    finally:
        elapsed_ns = (pacer.stopped_ns if pacer and pacer.stopped_ns is not None else min(time.monotonic_ns(), end)) - begin
        if pacer:
            totals["generated"] = pacer.generated
            totals["source_generated_not_submitted"] = pacer.discarded + totals["source_dispatch_expired"]
        span = elapsed_ns / 1e9
        report["window"]["elapsed_seconds"] = round(span, 6)
        elapsed_planned = min(totals["scheduled"], (elapsed_ns + period - 1) // period)
        report["window"]["source_duration_complete"] = elapsed_ns == end - begin
        totals["scheduled_in_elapsed_window"] = elapsed_planned
        totals["skipped_in_elapsed_window"] = elapsed_planned - totals["generated"]
        totals["scheduled_after_window_end"] = totals["scheduled"] - elapsed_planned
        totals["source_slots_missed"] = totals["scheduled"] - totals["generated"]
        totals["effective_hz"] = round(totals["generated"] / span, 3) if span else None
        if periodic:
            totals["mcu_admitted_hz"] = round(totals["mcu_admitted"] / span, 3) if span else None
        elif not stream:
            totals["device_applied_hz"] = round(totals["device_applied"] / span, 3) if span else None
        if queue_run:
            totals["host_admitted_hz"] = round(totals["host_admitted"] / span, 3) if span else None
        report["distinct_recent_dma_completion_samples"] = len(times)
        report["status_reads_recovered"] = recovered_status_reads
        report["output_samples_unconfirmed"] = missed_output_samples
        report["matrix_output"] = output_rate(first_output, last_output, boot)
        report["link_telemetry"] = link_deltas(first_link, last_link)
        if stream:
            for kind in kinds[1:]:
                records = frame_samples[kind]
                report[kind] = dict(samples=len(records), failed=sum("error" in r for r in records),
                                    delta=frame_counts_delta(records, kind))
        if periodic:
            queue_run.finish_periodic(events, report)
    if not stream:
        return None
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
    with journal_read(events, "before", args) as record:
        state = record["state"] = studio.call("status")
        identity = check_target(state, args)
        report["sdk_version"] = state["sdk_version"]
        if getattr(args, "template_queue", False):
            profile = state["selected"]["led_profile"]
            report["template_queue"] = dict(capacity=template_queue_capacity(state["selected"]),
                                            source_deadline_ms=TEMPLATE_DEADLINE_MS,
                                            recovery_profile=profile.get("template_recovery"))
        periodic = getattr(args, "periodic_template_admission", False)
        if periodic:
            report["periodic_template_admission"] = dict(capacity=template_queue_capacity(state["selected"]),
                    schema=PERIODIC_TEMPLATE_SCHEMA, source_deadline_ms=TEMPLATE_DEADLINE_MS,
                    planned_slot_sdk=state.get("periodic_template_schedule_api") is True)
        read_timing = getattr(args, "output_timing", False)
        if state.get("active") or led_state(state).get("writer") or led_state(state).get("on") is not False:
            raise RunError("WRITER_BUSY: 请为每个场景使用独立且停止输出的 Studio")
        before = sample(studio, state, args, running=False, record=record)
        boot, _ = device_stamp(before["status"])
    report["preflight_output_counter_available"] = output_counter(before, boot) is not None
    report["preflight_link_telemetry_available"] = before.get("link_telemetry") is not None
    write_line(events, measurement(state, before, "before"))
    events.flush()
    if periodic:
        report["periodic_template_preflight"] = periodic_statistics(studio, args, identity, boot)
    if args.check:
        report["status"] = "READY"
        return

    settings = dict(effect=getattr(args, "template_effect", None) or "chase", brightness=1,
                    color=[255, 255, 255], color2=[0, 0, 0], period_ms=1600, transition_ms=0,
                    direction=1, form=8, keep_phase=False, palette="custom")
    if getattr(args, "alternate_template_colors", False):
        settings.update(color=[255, 0, 0], color2=[255, 0, 0])
        report["template_color_sequence"] = "alternating_green_red_by_source_slot"
    report["settings"] = settings
    writer = None
    startup_error = None
    report["status"] = "FAILED"
    try:
        try:
            started = studio.call("start", dict(settings=settings, instance_id=identity[1],
                                  settings_revision=state["driver_settings"]["revision"], engineering_readback=True))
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
                    raise RunError("STALE_TIMING_CAPTURE: 时序读回与本场控制权或灯板启动代不匹配")
                report["output_timing"] = capture
                write_line(events, dict(event="output_timing", evidence=view))
                if capture.get("source") != ("frames" if args.mode == "frame" else "template"):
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
            original_writer = writer or (current_writer if same_instance else None)
            if (startup_error is None and same_instance and current.get("claimed")
                    and current_writer and writer in (None, current_writer)):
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
                    raise RunError("STALE_DEVICE: 启动收尾与原灯板、路径或启动代不符")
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
                report["shutdown_current_power_on"] = loss.get("current_power_on")
                write_line(events, dict(event="shutdown_route_loss", evidence=loss))
                if not readback:
                    report["shutdown_power_off_confirmed"] = loss.get("current_power_on") is False
                    report.setdefault("shutdown_release_confirmed", False)
                    raise RunError("LED_ROUTE_CHANGED: 原路由已失效，关断回执与供电分别记录", loss)
            with journal_read(events, "after", args, identity=identity, boot=boot, writer=writer) as record:
                record.update(state=current, evidence=readback)
                if state_identity(current) != identity and not (
                        readback and original.get("readback_path") == "verified_wireless_route"
                        and (readback.get("service_instance"), readback.get("instance_id")) == state_identity(current)
                        and readback.get("service_instance") == identity[0] and args.route == "wireless"):
                    raise RunError("STALE_DEVICE: 停灯后的当前实例无法对应原灯板")
                if original and not readback and original.get("readback_error"):
                    failed = original.get("route_recheck_error") or original["readback_error"]
                    raise RunError(f"{failed['code']}: 关断后状态读回未确认", failed)
                after = (validate_sample(readback, current, args, running=False) if readback else
                         sample(studio, current, args, running=False, status_only=bool(original or "passive_stop" in report), record=record))
                if device_stamp(after["status"])[0] != boot:
                    raise RunError("DEVICE_REBOOTED: 停灯期间灯板启动代改变")
            write_line(events, measurement(current, after, "after"))
            facts = after["status"].get("status_facts") or after["status"]
            powered = facts.get("powered")
            report["shutdown_power_off_confirmed"] = (powered is False) if type(powered) is bool else None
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
    if not periodic and report["distinct_recent_dma_completion_samples"] < 2:
        gaps.append("当前灯板的真实普通画面完成样本不足")
    if not periodic and report.get("output_samples_unconfirmed"):
        gaps.append("部分电气输出采样返回未知，已保留独立状态读回")
    if report["source"]["source_slots_missed"]:
        gaps.append("生产者未覆盖全部 25/50 Hz 原发送槽位")
    if report["source"].get("source_generated_not_submitted"):
        gaps.append("部分已生成模板在本地提交前超过源时隙")
    if read_timing and report.get("output_timing_error"):
        gaps.append("本场输出时序采样不完整")
    if args.mode == "template":
        if periodic:
            statistics = report.get("periodic_template_statistics") or {}
            if not statistics.get("delta") or not statistics.get("mcu_receipts_match"):
                gaps.append("周期模板缺少同段统计或接纳原号无法核对")
            if report["source"]["mcu_admission_unconfirmed"]:
                gaps.append("部分模板更新缺少 MCU 接纳证明")
        elif report["source"]["application_unconfirmed"]:
            gaps.append("部分模板更新缺少设备实际应用回执")
        if report["source"]["device_not_executed"]:
            gaps.append("部分模板槽位被设备明确拒绝并跳过")
        if report["source"].get("host_queue_full"):
            gaps.append("部分模板槽位因 HOST 队列已满未接纳")
        if report["source"].get("host_rate_limited"):
            gaps.append("部分模板槽位被 HOST 限频拒绝，未提交灯板")
        if report["source"].get("host_slot_expired_before_admission") or report["source"].get("host_slot_expired_after_admission"):
            gaps.append("部分模板槽位超过 HOST 下发时限，未提交灯板")
        if report["source"].get("expired_before_admission") or report["source"].get("expired_after_admission"):
            gaps.append("部分模板槽位到原期限仍未被 MCU 接纳" if periodic else "部分模板槽位到原期限仍未实际应用")
        if not periodic and report["matrix_output"] is None:
            gaps.append("缺少同启动代的板内成功输出累计值及设备采样时间")
    if args.mode == "frame":
        gaps.extend(frame_measurement_gaps(report, getattr(args, "frame_counts", False)))
    report["evidence_gaps"] = gaps
    report["status"] = ("EVIDENCE_INCOMPLETE" if gaps else
                        "CAPTURED_30_MIN" if args.seconds == CASE_SECONDS else "CAPTURED_SHORT")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8080, help="Running Studio loopback port")
    parser.add_argument("--uid", required=True, type=str.upper)
    parser.add_argument("--route", required=True, choices=("usb", "wireless"))
    parser.add_argument("--mode", required=True, choices=("template", "frame"), help="Expected active driver mode")
    parser.add_argument("--fps", required=True, choices=(2, 10, 25, 50), type=int, help="Expected active driver rate")
    parser.add_argument("--out", required=True, type=Path, help="New evidence directory")
    parser.add_argument("--check", action="store_true", help="Read-only preflight")
    delivery = parser.add_mutually_exclusive_group()
    delivery.add_argument("--template-queue", action="store_true",
                          help="Use the existing template queue and read applied outcomes")
    delivery.add_argument("--periodic-template-admission", action="store_true",
                          help="Use the H09 hard-cut template queue with independent MCU and output counts")
    parser.add_argument("--template-effect", choices=("chase", "solid"),
                        help="Use one of the effects available in the Studio browser")
    parser.add_argument("--alternate-template-colors", action="store_true",
                        help="Switch between green and red at the selected template submission rate")
    parser.add_argument("--frame-counts", action="store_true",
                        help="Read independent Host and LED display counters using SDK 0.2.16 or newer")
    parser.add_argument("--output-timing", action="store_true",
                        help="Capture LED timing once after the send window when the device supports it")
    parser.add_argument("--seconds", type=int, default=CASE_SECONDS, help="Shorter runs never count as 30 min")
    args = parser.parse_args(argv)
    if (args.template_effect or args.alternate_template_colors) and args.mode != "template":
        parser.error("灯效和双色选项仅适用于 --mode template")
    if args.frame_counts and args.mode != "frame":
        parser.error("--frame-counts 仅适用于画面模式")
    if (args.template_queue or args.periodic_template_admission) and args.mode != "template":
        parser.error("模板队列和周期接纳仅适用于 --mode template")
    if not re.fullmatch(r"[0-9A-F]{24}", args.uid) or not 1 <= args.port <= 65535 or not 5 <= args.seconds <= CASE_SECONDS:
        parser.error("需要完整24位十六进制 UID、有效端口和 5–1800 秒")
    try:
        args.out.mkdir(mode=0o700, parents=True, exist_ok=False)
    except OSError as error:
        parser.exit(2, f"无法创建新的证据目录 {args.out} ({error})\n")
    report = dict(status="BLOCKED", uid=args.uid, route=args.route, mode=args.mode, fps=args.fps, brightness=1,
                  requested_seconds=args.seconds, preflight=args.check)

    capture = SoakEvidence(args.out)
    try:
        with catch_termination(), capture.open() as (events, inputs):
            run(Studio(args.port), args, events, inputs, report)
    except (RunError, KeyError, TypeError, ValueError, OSError, KeyboardInterrupt) as error:
        if isinstance(error, KeyboardInterrupt):
            report["status"] = "INTERRUPTED"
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
