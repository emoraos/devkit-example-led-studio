# File version: 0.3.56
# SPDX-License-Identifier: MIT
"""Bounded soak journals, shared by installed LED Studio and the browser runner."""

from contextlib import ExitStack, contextmanager
import errno
import gzip
import json
import os
from pathlib import Path
import shutil
import signal
import sys
from threading import Lock
import time


MIB = 1024 * 1024
MIN_FREE = 512 * MIB
JOURNAL_LIMIT = 256 * MIB
RESULT_RESERVE = MIB
BLOCK_SIZE = 256 * 1024
FLUSH_INTERVAL = 0.25
SPACE_CHECK_INTERVAL = 0.5

# Successful queued template replies contain both summary fields and detailed
# step diagnostics. The complete reply is always in the lossless journal.
ADMISSION_FIELDS = {"command_sequence", "host_admitted", "owner_request", "submitted_at_unix_ms",
                    "template_cadence"}
OUTCOME_FIELDS = ADMISSION_FIELDS | {"admitted_runtime_revision", "device_result", "host_observation_elapsed_us",
                                    "mcu_admitted", "original_operation", "received_at_unix_ms", "route"}


def json_line(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"


def compact_input(line):
    row = json.loads(line)
    event = row.get("event")
    if event not in ("admission", "outcome") or any(
            name in row for name in ("error", "detail", "outcome_error")) or row.get("warmup"):
        return line
    receipt = row.get("receipt") or {}
    response = receipt.get("response") or {}
    result = response.get("result") or {}
    if (receipt.get("reason") or receipt.get("readback_attempts") or response.get("error")
            or result.get("reason") or result.get("recovery")
            or (event == "admission" and (receipt.get("status"), result.get("status")) != ("ACCEPTED", "ACCEPTED"))
            or (event == "outcome" and (receipt.get("status"), result.get("mcu_admitted")) != ("COMPLETED", True))
            or (result.get("device_result") or {}).get("code", 0) != 0):
        return line

    keep = ADMISSION_FIELDS if event == "admission" else OUTCOME_FIELDS
    fields = {k: v for k, v in result.items() if k in keep and v is not None}
    row["receipt"] = {
        **{k: receipt[k] for k in ("request_id", "status", "command_id", "device_applied") if k in receipt},
        "response": {"request_id": response.get("request_id"), "result": fields},
    }
    return json_line(row)


class EvidenceError(OSError):
    """The active measurement must stop because evidence is incomplete."""

    def __init__(self, code, path, message):
        self.code, self.path = code, path
        super().__init__(f"{code} ({path}): {message}")


class Journal:
    def __init__(self, capture, stream, original=None):
        self.capture = capture
        self.stream, self.original = stream, original
        self.plain = bytearray()
        self.raw = bytearray()
        self.pending = self.committed = self.omitted = 0
        self.flush_at = time.monotonic() + FLUSH_INTERVAL
        self.name = Path(stream.name).name

    def write(self, line):
        if self.capture.failure:
            self.omitted += 1
            if not self.capture.cleaning_up:
                raise self.capture.failure
            return
        raw = line.encode("utf-8")
        if len(raw) > RESULT_RESERVE:
            self.omitted += 1
            error = EvidenceError("EVIDENCE_RECORD_LIMIT", self.name, f"row exceeds {RESULT_RESERVE} bytes")
            if not self.capture.fail(error):
                raise error
            return
        plain = compact_input(line).encode("utf-8") if self.original else raw
        self.plain.extend(plain)
        if self.original:
            self.raw.extend(raw)
        self.pending += 1
        if not self.original or len(self.raw) >= BLOCK_SIZE or time.monotonic() >= self.flush_at:
            self.flush()

    def flush(self):
        if not self.pending:
            return
        writes = [(self.stream, self.plain)]
        if self.original:
            # Concatenated gzip members remain readable at every completed block.
            writes.insert(0, (self.original, gzip.compress(self.raw, compresslevel=1, mtime=0)))
        if self.capture.append(writes, self.name):
            self.committed += self.pending
        else:
            self.omitted += self.pending
        self.pending = 0
        self.plain.clear()
        self.raw.clear()
        self.flush_at = time.monotonic() + FLUSH_INTERVAL

    def begin_cleanup(self):
        self.capture.cleaning_up = True

    def statistics(self):
        return dict(committed_rows=self.committed, unwritten_rows_seen=self.omitted + self.pending)


class SoakEvidence:
    """One directory per run. The two input views commit together."""

    def __init__(self, directory, *, limit=JOURNAL_LIMIT, min_free=MIN_FREE):
        self.directory = directory
        self.limit, self.min_free = limit, min_free
        self.failure, self.cleaning_up = None, False
        self.bytes_written, self.next_space_check = 0, 0.0
        self.events = self.inputs = None
        self.lock = Lock()
        self.result_stage = directory / ".result.pending"

    def fail(self, error):
        self.failure = self.failure or error
        return self.cleaning_up

    def check_space(self, name):
        now = time.monotonic()
        if now >= self.next_space_check:
            free = shutil.disk_usage(self.directory).free
            if free < self.min_free:
                raise EvidenceError("EVIDENCE_LOW_SPACE", name, f"{free} bytes available, require {self.min_free}")
            self.next_space_check = now + SPACE_CHECK_INTERVAL

    def append(self, writes, name):
        with self.lock:
            if self.failure:
                if self.cleaning_up:
                    return False
                raise self.failure
            touched = []
            try:
                total = sum(len(data) for _, data in writes)
                if self.bytes_written + total > self.limit:
                    raise EvidenceError("EVIDENCE_SIZE_LIMIT", name, f"journals would exceed {self.limit} bytes")
                self.check_space(name)
                for stream, data in writes:
                    touched.append((stream, stream.tell()))
                    if stream.write(data) != len(data):
                        raise OSError(errno.EIO, "short journal write")
                self.bytes_written += total
                return True
            except BaseException as error:
                for stream, offset in reversed(touched):
                    try:
                        stream.truncate(offset)
                        stream.seek(offset)
                    except OSError as rollback:
                        self.fail(EvidenceError("EVIDENCE_ROLLBACK_FAILED", name, str(rollback)))
                if not isinstance(error, OSError):
                    raise
                if not isinstance(error, EvidenceError):
                    error = EvidenceError("EVIDENCE_WRITE_FAILED", name, str(error))
                if not self.fail(error):
                    raise error
                return False

    @contextmanager
    def open(self):
        try:
            # Allocate the small terminal report independently of the journals.
            with self.result_stage.open("xb", buffering=0) as stream:
                if stream.write(bytes(RESULT_RESERVE)) != RESULT_RESERVE:
                    raise OSError(errno.ENOSPC, "could not reserve result.json space")
                os.fsync(stream.fileno())
            self.check_space("preflight")
            with ExitStack() as files:
                def create(name):
                    return files.enter_context((self.directory / name).open("xb", buffering=0))

                self.events = Journal(self, create("events.jsonl"))
                raw = create("inputs.jsonl.gz")
                self.inputs = Journal(self, create("inputs.jsonl"), raw)
                self.append([(raw, gzip.compress(b"", mtime=0))], "inputs.jsonl.gz")
                try:
                    yield self.events, self.inputs
                finally:
                    self.cleaning_up = True
                    self.inputs.flush()
                    for stream in (self.events.stream, self.inputs.stream, raw):
                        try:
                            os.fsync(stream.fileno())
                        except OSError as error:
                            self.fail(EvidenceError("EVIDENCE_WRITE_FAILED", Path(stream.name).name, str(error)))
        except OSError as error:
            # Operational I/O inside a successful open (HTTP, witness, ...)
            # retains its own error category.
            if self.inputs is None:
                self.fail(error if isinstance(error, EvidenceError) else
                          EvidenceError("EVIDENCE_WRITE_FAILED", "preflight", str(error)))
            raise

    def finish(self, report):
        """Write an atomic terminal report. Return false if it could not be completed."""
        if self.failure:
            report.update(status=self.failure.code, evidence_error=str(self.failure))
        report["journal"] = dict(format="soak-journal/2", bytes=self.bytes_written, limit_bytes=self.limit,
                                 min_free_bytes=self.min_free, events=self.events.statistics() if self.events else None,
                                 inputs=self.inputs.statistics() if self.inputs else None)
        result = self.directory / "result.json"
        try:
            data = (json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode()
            if len(data) > RESULT_RESERVE:
                report["status"] = "EVIDENCE_RESULT_LIMIT"
                data = json_line({k: report[k] for k in (
                    "status", "uid", "journal", "shutdown_confirmed", "shutdown_power_off_confirmed")
                    if k in report}).encode()
            with self.result_stage.open("r+b", buffering=0) as stream:
                if stream.write(data) != len(data):
                    raise OSError(errno.EIO, "short result write")
                stream.truncate()
                os.fsync(stream.fileno())
            self.result_stage.replace(result)
        except OSError as error:
            report["status"] = "EVIDENCE_RESULT_FAILED"
            print(f"{result}: {error}; terminal status: {report.get('evidence_error') or report.get('error') or report['status']}",
                  file=sys.stderr)
            return False
        return True


def begin_cleanup(events):
    if isinstance(events, Journal):
        events.begin_cleanup()


@contextmanager
def catch_termination():
    def terminate(*_):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)
