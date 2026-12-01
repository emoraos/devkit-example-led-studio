# File version: 0.3.68
# SPDX-License-Identifier: MIT
"""Require current route and writer proofs before consuming browser intent."""

from copy import deepcopy

import pytest

from aibox_led.lighting import controller


def test_wireless_playback_expires_on_sustained_loss_or_missing_page(monkeypatch):
    producer = object.__new__(controller.FinnoxProducer)
    last = 20
    playback = controller.BrowserPlayback("page", "service", "old", "writer", "token", (), 25, last,
                                         armed=True, until=35)
    producer.browser_playback = playback
    monkeypatch.setattr(controller.time, "monotonic", lambda: 27.9)
    assert producer._live_playback() is playback
    monkeypatch.setattr(controller.time, "monotonic", lambda: 28)
    assert producer._live_playback() is None
    playback.seen = 34
    producer.browser_playback = playback
    monkeypatch.setattr(controller.time, "monotonic", lambda: 35)
    assert producer._live_playback() is None


def proof():
    uid = "A" * 24
    host = "B" * 24
    route = dict(kind="wireless", uid=uid, host_uid=host, host_instance_id="host",
                 network_id="network", slot=2, binding_generation="3",target_boot="4")
    playback = controller.BrowserPlayback("page","service","old","writer","token",
                                         controller.wireless_binding(route),25,0,
                                         until=controller.time.monotonic()+60,stream="old-stream")
    permit = dict(schema="finnox.led.playback_recovery/1",state="ready",cause="rf_link_lost",
                  service_instance="service",previous_instance_id="old",previous_writer_id="writer",
                  instance_id="new",old_output_stopped=True,safe_to_start=True,
                  expires_at_unix_ms="10100")
    device = dict(uid=uid,instance_id="new",fixture=False,led=dict(writer=None,template={}), network=dict(
        access=dict(mode="wireless",current_control_path="wireless",business_ready=True),
        membership=dict(host_uid=host,network_id="network"),wireless_route=route,playback_recovery=permit),
        led_settings=dict(schema="finnox.led.settings/1",state="active",instance_id="new",
                          revision="4",observed_at_unix_ms="10000",
                          effective=dict(mode="frame",fps=25,period_us=40000,reservation=None)))
    return playback,device


@pytest.mark.parametrize("path,value",[
    (("network","playback_recovery"),"malformed"),
    (("network","playback_recovery","previous_writer_id"),"other"),
    (("network","playback_recovery","cause"),"user_changed_route"),
    (("network","playback_recovery","expires_at_unix_ms"),"10000"),
    (("network","wireless_route","binding_generation"),"5"),
    (("led","writer"),{"writer_id":"other"}),
    (("led","template","stop_confirmation"),{"state":"pending"}),
    (("led","template","output_mutation_blocked"),True),
    (("led_settings","effective","fps"),50),
    (("network","playback_recovery","old_output_stopped"),None),
])
def test_resume_proof_rejects_wrong_identity_or_unconfirmed_safety(monkeypatch,path,value):
    monkeypatch.setattr(controller.time,"time_ns",lambda:10_000_000_000)
    playback,current=proof()
    assert controller.FinnoxProducer._resume_proof(playback,current)
    wrong=deepcopy(current)
    owner=wrong
    for field in path[:-1]:
        owner=owner[field]
    owner[path[-1]]=value
    assert not controller.FinnoxProducer._resume_proof(playback,wrong)


def staged_clock(monkeypatch):
    clock = [12]
    monkeypatch.setattr(controller.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(controller.time, "time_ns", lambda: clock[0] * 1_000_000_000)
    playback, device = proof()
    playback.until, playback.limit, playback.seen = 15, 26, 12
    playback.initial_expiry_ms = 15000
    producer = object.__new__(controller.FinnoxProducer)
    producer.browser_playback = playback
    permit = device["network"]["playback_recovery"]
    permit.update(phase="revalidating", recovery_id="recovery-1", state="pending_settings",
                  safe_to_start=False, expires_at_unix_ms="20000")
    return clock, playback, producer, device, permit


def test_manager_phases_can_complete_after_the_initial_deadline(monkeypatch):
    clock, playback, producer, device, permit = staged_clock(monkeypatch)
    producer._accept_playback_phase(device)
    assert playback.until == 20
    # A duplicate projection cannot advance the deadline.
    clock[0] = 16
    playback.seen = 16
    permit["expires_at_unix_ms"] = "24000"
    producer._accept_playback_phase(device)
    assert playback.until == 20
    clock[0] = 19
    playback.seen = 19
    permit.update(phase="ready_window", state="ready", safe_to_start=True, expires_at_unix_ms="22000")
    producer._accept_playback_phase(device)
    assert playback.until == 22
    assert producer._resume_proof(playback, device)
    clock[0] = 22
    assert not producer._resume_proof(playback, device)
    clock[0] = 26
    assert producer._live_playback() is None


def test_frame_setting_stage_expires_without_reviving_old_intent(monkeypatch):
    clock, playback, producer, device, permit = staged_clock(monkeypatch)
    producer._accept_playback_phase(device)
    clock[0] = 21
    playback.seen = 21
    permit.update(phase="ready_window", state="ready", safe_to_start=True, expires_at_unix_ms="24000")
    producer._accept_playback_phase(device)
    assert not producer._resume_proof(playback, device)
    clock[0] = 26
    assert producer._live_playback() is None


def test_phase_cannot_reassign_existing_intent_to_another_manager_recovery(monkeypatch):
    clock, playback, producer, device, permit = staged_clock(monkeypatch)
    producer._accept_playback_phase(device)
    permit.update(recovery_id="recovery-2",phase="ready_window",state="ready",safe_to_start=True)
    producer._accept_playback_phase(device)
    assert producer.browser_playback is None


def test_ready_phase_cannot_exceed_absolute_ceiling(monkeypatch):
    clock, playback, producer, device, permit = staged_clock(monkeypatch)
    producer._accept_playback_phase(device)
    playback.until, playback.seen = 25, 24
    clock[0] = 24
    permit.update(phase="ready_window",state="ready",safe_to_start=True,expires_at_unix_ms="27000")
    producer._accept_playback_phase(device)
    assert playback.until == 26


def test_a_staged_ready_proof_cannot_invent_the_original_recovery_id(monkeypatch):
    _, playback, producer, device, permit = staged_clock(monkeypatch)
    permit.update(phase="ready_window",state="ready",safe_to_start=True,expires_at_unix_ms="15000")
    producer._accept_playback_phase(device)
    assert playback.recovery_id is None
    assert not producer._resume_proof(playback, device)


def retained_ready(permit):
    permit.update(phase="ready_window",state="ready",safe_to_start=True,
                  entered_at_unix_ms="16000",expires_at_unix_ms="19000",
                  revalidation={k:permit[k] for k in
                                ("recovery_id","previous_instance_id","previous_writer_id","instance_id")})
    permit["revalidation"].update(entered_at_unix_ms="10000",expires_at_unix_ms="18000")


def test_ready_can_recover_a_missed_intermediate_projection(monkeypatch):
    clock, playback, producer, device, permit = staged_clock(monkeypatch)
    clock[0] = 17
    playback.seen = 17
    retained_ready(permit)
    producer._accept_playback_phase(device)
    assert playback.recovery_id == "recovery-1"
    assert playback.until == 19
    assert producer._resume_proof(playback, device)
    permit["revalidation"]["previous_writer_id"] = "other"
    assert not producer._resume_proof(playback, device)


@pytest.mark.parametrize("field,value",[
    ("previous_writer_id","other"),
    ("instance_id","other"),
    ("recovery_id","other"),
    ("entered_at_unix_ms","15100"),
    ("expires_at_unix_ms","15900"),
])
def test_retained_revalidation_needs_matching_lineage_and_timely_transitions(monkeypatch,field,value):
    clock, playback, producer, device, permit = staged_clock(monkeypatch)
    clock[0] = 17
    playback.seen = 17
    retained_ready(permit)
    permit["revalidation"][field] = value
    producer._accept_playback_phase(device)
    assert playback.recovery_id is None
    assert not producer._resume_proof(playback, device)


def test_staffed_page_waits_for_fresh_field_return(monkeypatch):
    from threading import RLock
    clock, playback, producer, device, permit = staged_clock(monkeypatch)
    producer.lock = RLock()
    producer.browser_page = None
    playback.armed, playback.play_seen = True, 12
    for second in range(13, 66):
        clock[0] = second
        producer.browser_heartbeat("visitor")
        producer.browser_heartbeat("page", playing=True)
    assert producer._live_playback() is playback and not producer._resume_proof(playback, device)
    retained_ready(permit)
    permit.update(interrupted_at_unix_ms="12000", return_verified_at_unix_ms="65248",
                  entered_at_unix_ms="72000", expires_at_unix_ms="75000")
    permit["revalidation"].update(entered_at_unix_ms="65248", expires_at_unix_ms="73248")
    clock[0] = 72
    producer.browser_heartbeat("page", playing=True)
    producer._accept_playback_phase(device)
    assert producer._resume_proof(playback, device)
    assert playback.until == 75
    clock[0] = 75
    assert not producer._resume_proof(playback, device)


def test_reader_cannot_renew_play_intent_after_gap(monkeypatch):
    from threading import RLock
    clock, playback, producer, device, permit = staged_clock(monkeypatch)
    producer.lock = RLock()
    producer.browser_page = None
    playback.armed, playback.play_seen = True, 12
    for second in range(13, 66):
        clock[0] = second
        producer.browser_heartbeat("other", playing=True)
        producer.browser_heartbeat("page", playing=second > 23)
    assert producer._live_playback() is None

def test_usb_return_requires_current_idle_proof_original_lamp_and_boot(monkeypatch):
    playback, device = proof()
    device["network"]["access"].update(mode="wired", current_control_path="usb")
    device["driver_identity"] = {"boot": "811777"}
    playback.transport = "usb"
    playback.binding = controller.playback_binding(device, "usb")
    permit = device["network"]["playback_recovery"]
    permit["cause"] = "usb_disconnected"
    monkeypatch.setattr(controller.time, "time_ns", lambda: 10000 * 1_000_000)
    assert controller.FinnoxProducer._resume_proof(playback, device)
    for key, value in (("uid", "C"*24), ("driver_identity", {"boot":"811778"}),
                       ("led", {"writer":{"writer_id":"other"}})):
        changed = deepcopy(device)
        changed[key] = value
        assert not controller.FinnoxProducer._resume_proof(playback, changed)
    for key, value in (("old_output_stopped", False), ("safe_to_start", False),
                       ("cause", "rf_link_lost"), ("previous_writer_id", "other-page")):
        changed = deepcopy(device)
        changed["network"]["playback_recovery"][key] = value
        assert not controller.FinnoxProducer._resume_proof(playback, changed)
