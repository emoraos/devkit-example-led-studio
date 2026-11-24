// File version: 0.3.36
// SPDX-License-Identifier: MIT
// Browser transport for the local producer. MQTT credentials stay in Python.
import {errorText, hasText, t} from './i18n.js';

function resultStatus(status) {
  return t(hasText(status) ? status : 'unconfirmed');
}

function describeResult(status, result, commandId) {
  const original = result?.original_operation?.operation;
  const ref = original ? t('operation', original) : commandId ? t('command', commandId) : null;
  return ref ? t('resultRef', status, ref) : status;
}

export function errorMessage(error) {
  const cleanup = error?.startup_cleanup;
  if (!cleanup) return errorText(error);
  const start = error.result?.result, release = error.release_result;
  const releaseResult = release?.response?.result;
  return [
    errorText(error),
    t('startCommand') + ' · ' + describeResult(resultStatus(cleanup.start_status), start, start?.command_id || error.request_id),
    t('releaseCommand') + ' · ' + describeResult(resultStatus(release?.status), releaseResult, release?.command_id || release?.request_id),
    releaseResult?.output_stopped === true ? t('stopped') : '',
  ].filter(Boolean).join(' · ');
}

function stopReadback(stopped, writer) {
  return [t(stopped === true ? 'stopped' : 'stopUnconfirmed'),
    t(!writer ? 'controlUnconfirmed' : writer.writer_id === null ? 'controlReleased' : 'controlHeld')].join(' · ');
}

function shutdownResults(record, writer) {
  if (!record) return null;
  const release = record.release;
  const result = release?.response?.result;
  const confirmed = release?.status === 'APPLIED' && release.device_applied === true;
  const label = release?.status === 'APPLIED' && !confirmed ? t('unconfirmed') : resultStatus(release?.status);
  return {receipt:describeResult(label, result),
    readback:stopReadback(result?.output_stopped, writer ?? record.writer_readback)};
}

function routeShutdownResults(loss, release, writer) {
  if (!loss) return shutdownResults(release, writer);
  const status = loss.status === 'APPLIED' && !loss.original_operation?.operation ? t('unconfirmed') :
    loss.status === 'NOT_SENT' ? t('stopNotSent') :
    loss.status === 'OUTCOME_UNKNOWN' ? t('stopUnknown') : resultStatus(loss.status);
  let receipt = describeResult(status, loss, loss.command_id);
  if (release?.release?.status === 'APPLIED' && release.release.device_applied === true && loss.status === 'NOT_SENT')
    receipt = shutdownResults(release).receipt + ' · ' + receipt;
  return {receipt, readback:stopReadback(loss.output_stopped, writer ?? loss.writer_readback)};
}

function lampDisplayKey(lamp) {
  if (!lamp) return null;
  const uid = /^[a-f0-9]{24}$/i.test(lamp.uid) ? lamp.uid.toUpperCase() : null;
  const identity = uid ?? lamp.id ?? lamp.instance_id;
  return identity ? JSON.stringify([lamp.fixture, uid !== null, identity]) : null;
}

export function firstTemplateReceipt(first) {
  const receipt = first?.receipt;
  if (!receipt) return null;
  if (receipt.fixture === true) return t('simulatedOutput');
  const original = receipt.original_operation?.operation;
  const status = receipt.status === 'APPLIED' && (receipt.device_applied !== true || !original)
    ? t('unconfirmed') : resultStatus(receipt.status);
  return describeResult(status, receipt, receipt.command_id || receipt.request_id);
}

function localError(code) {
  return Object.assign(Error(errorText({code})), {code});
}

export class Producer extends EventTarget {
  constructor(pageId = globalThis.crypto?.randomUUID?.().replaceAll('-', ''), {previewOnly = false} = {}) {
    super();
    this.connected = this.online = this.active = this.claimed = false;
    this.status = {}; this.capabilities = {}; this.devices = []; this.selected = null;
    this.revision = this.sequence = this.sent = this.skipped = 0;
    this.lastAck = {}; this.settings = null; this.stopped = false;
    this.pageId = pageId;
    this.pageOwnsWriter = true;
    if (!previewOnly) this.timer = setInterval(() => this.poll(), 500);
  }
  changed() { this.dispatchEvent(new Event('change')); }
  note(text) { this.dispatchEvent(new CustomEvent('note', {detail:text})); }
  async api(path, body, exitCause) {
    const headers = {};
    const heartbeat = path === 'status' && !this.stopped && !this.stopInFlight && !this.exitInFlight && !globalThis.document?.hidden;
    if (this.pageId && (heartbeat || path === 'start' || path === 'stop')) headers['X-Studio-Page'] = this.pageId;
    if (exitCause) headers['X-Studio-Exit'] = exitCause;
    const response = await fetch('/api/' + path, body === undefined ? {cache:'no-store', headers} : {
      method:'POST', headers:{...headers,'Content-Type':'application/json'}, body:JSON.stringify(body),
      keepalive:Boolean(exitCause)
    });
    const value = await response.json();
    if (!response.ok) {
      const error = Error(errorMessage(value.error));
      error.code = value.error?.code; error.detail = value.error; throw error;
    }
    if(value.schema === 'finnox.led.producer/1')this.adopt(value);
    return value;
  }
  adopt(value) {
    const revision = BigInt(value.snapshot_revision ?? 0);
    if (revision < (this.snapshotRevision ?? 0n)) return;
    this.snapshotRevision = revision;
    const previous = this.selected?.instance_id, reattaching = this.reattachingUid;
    const previouslyConfigured = Boolean(this.driverSettings);
    this.service = value.service; this.selected = value.selected; this.devices = value.devices;
    this.connected = value.service.connected; this.online = value.service.online;
    const driver = value.driver_settings;
    this.driverSettings = this.connected && this.online && value.ready === true && this.selected &&
      (driver?.instance_id == null || driver.instance_id === this.selected.instance_id) &&
      (driver?.state == null || driver.state === 'active') ? driver : null;
    // A change of route generation keeps this lamp's layout. Output
    // commands still use the current configuration and connection.
    const identity = lampDisplayKey(this.selected);
    if (identity && identity !== this.displayIdentity) {
      this.displayIdentity = identity;
      this.lastDisplayMode = null;
    }
    if (identity && this.mode && !this.stopInFlight) this.lastDisplayMode = this.mode;
    this.reattachingUid = value.reattaching_uid;
    this.activeControlApi = value.active_control_api === true;
    this.active = value.active; this.claimed = Boolean(value.claimed);
    this.writerId = value.writer_id; this.sent = value.sent; this.skipped = value.skipped;
    this.pageOwnsWriter = value.browser_page === undefined || value.browser_page === this.pageId;
    this.exitOwner = this.pageOwnsWriter && value.writer_id && this.selected?.instance_id ?
      {instance_id:this.selected.instance_id, expected_writer_id:value.writer_id} : null;
    this.capabilities = value.features; this.missing = value.missing;
    this.settings = value.settings;
    this.lastAck = value.last_result || {};
    this.lastCommand = value.last_command || {};
    this.firstTemplate = value.first_template ?? null;
    const release=this.lastRelease=value.last_release;
    this.routeShutdown=value.route_shutdown;
    const stop=this.routeShutdown ?? release, led=this.selected?.led;
    const sameDevice=stop?.uid && stop.uid===this.selected?.uid && stop.instance_id===this.selected.instance_id &&
      stop.service_instance===value.service.service_instance && this.connected && this.online;
    const writer=sameDevice && led ? (led.writer===null ? {writer_id:null} :
      led.writer?.writer_id ? {writer_id:led.writer.writer_id} : null) : null;
    this.stopWriter = writer;
    this.route = value.selected?.network?.access?.current_control_path ?? value.route;
    this.status = {ready:value.ready, fixture:value.selected?.fixture,
      light:value.selected?.light, led:value.selected?.led, connection:value.selected?.connection,
      error:value.error,
      hardware_online:value.selected?.fixture === false &&
        (value.selected?.led?.native?.status_valid === true || value.selected?.light?.valid === true)};
    const verifiedSuccessor=release?.readback_path==='verified_wireless_route' &&
      previous===release.instance_id && this.selected?.instance_id===release.readback?.instance_id;
    if (this.reattachingUid && !this.ready && !reattaching)
      this.note('reconnectLamp');
    else if (this.reattachingUid && this.ready && this.driverSettings && !previouslyConfigured)
      this.note('rejoined');
    else if (this.reattachingUid && this.ready && !this.driverSettings &&
             (!reattaching || previous !== this.selected?.instance_id || previouslyConfigured))
      this.note('newSettings');
    else if (!this.reattachingUid && previous && previous !== this.selected?.instance_id && !verifiedSuccessor)
      this.note('selectionChanged');
    this.changed();
  }
  async connect() {
    this.stopped = false;
    await this.api('catalog', {});
    this.note(null);
  }
  async select(deviceId) {
    await this.api('select', {device_id:deviceId});
    this.note(null);
  }
  async poll() {
    if (this.polling || this.stopped) return;
    this.polling = true;
    try { await this.api('status'); }
    catch (error) {
      this.connected = this.active = this.claimed = false;
      this.driverSettings = null;
      this.stopWriter = null;
      this.note(error); this.changed();
    } finally { this.polling = false; }
  }
  get shutdown() { return routeShutdownResults(this.routeShutdown, this.lastRelease, this.stopWriter); }
  get ready() { return this.connected && this.online && this.status.ready === true; }
  get otherOwner() {
    return Boolean(this.status.led?.writer && (!this.pageOwnsWriter ||
      this.status.led.writer.writer_id !== this.writerId));
  }
  supports(mode) { return this.capabilities[mode] === true; }
  get mode() {
    const mode = this.driverSettings?.effective?.mode;
    return mode === 'frame' ? 'canvas' : mode === 'effect' ? 'effect' : null;
  }
  get displayMode() { return this.lastDisplayMode ?? null; }
  async effectCommand(path, body) {
    const writer = this.writerId, admission = this.driverSettings, service = this.service?.service_instance;
    const previous = this.effectInFlight;
    if (path === 'update') this.latestEffectUpdate = body;
    const command = (async () => {
      if (previous) await previous.catch(() => {});
      const delay = (this.effectReadyAt ?? 0) - performance.now();
      if (delay > 0) await new Promise(resolve => setTimeout(resolve, Math.ceil(delay)));
      if (path === 'update' && this.latestEffectUpdate !== body) return;
      if (!this.active || !this.pageOwnsWriter || this.stopInFlight || this.exitInFlight || this.stopped ||
          !this.ready || this.mode !== 'effect' || writer !== this.writerId ||
          body.instance_id !== this.selected?.instance_id || service !== this.service?.service_instance ||
          admission?.revision !== this.driverSettings?.revision)
        throw localError('NO_WRITER');
      try { return await this.api(path, body); }
      finally { this.effectReadyAt = performance.now() + admission.effective.period_us / 1000; }
    })();
    this.effectInFlight = command;
    try { return await command; }
    finally { if (this.effectInFlight === command) this.effectInFlight = null; }
  }
  async start(settings) {
    if (!this.ready || this.stopped || this.exitInFlight) throw localError('DEVICE_UNAVAILABLE');
    if (this.active || this.startInFlight || this.stopInFlight) throw localError('OUTPUT_ACTIVE');
    if (!this.supports(this.mode)) throw localError('LED_SETTINGS_NOT_ACTIVE');
    const instanceId = this.selected.instance_id, admission = this.driverSettings;
    this.starting = this.mode;
    this.firstTemplate = null;
    // Capture START independently of delayed edits and change listeners.
    const start = this.api('start', {settings, instance_id:instanceId, settings_revision:admission.revision});
    this.startInFlight = start;
    this.changed();
    try {
      const reply = await start;
      if (reply.active && this.active && this.starting === 'effect')
        this.effectReadyAt = performance.now() + admission.effective.period_us / 1000;
      this.revision++;
    } finally {
      this.starting = null;
      this.startInFlight = null;
      this.changed();
    }
  }
  async update(settings) {
    const start = this.startInFlight;
    if (start) {
      const edit = {settings};
      this.startEdit = edit;
      const reply = await start.catch(() => null);
      if (this.startEdit !== edit) return;
      this.startEdit = null;
      // Deliver the latest edit only to the writer acquired by this START.
      if (!reply?.active || !reply.writer_id || this.writerId !== reply.writer_id ||
          this.selected?.instance_id !== reply.selected?.instance_id ||
          this.service?.service_instance !== reply.service?.service_instance ||
          this.driverSettings?.revision !== reply.driver_settings?.revision || !this.active) return;
    }
    if (this.stopInFlight || this.exitInFlight || this.stopped) return;
    if (!this.active) { this.settings = {...settings}; this.changed(); return; }
    if (!this.pageOwnsWriter) return;
    if (!this.ready || !this.supports(this.mode)) throw localError('LED_SETTINGS_CHANGED');
    if (this.mode === 'effect' && !this.effectInFlight &&
        JSON.stringify(settings) === JSON.stringify(this.settings)) return;
    const body = {settings, instance_id:this.selected.instance_id,
      settings_revision:this.driverSettings.revision,
      expected_writer_id:this.writerId ?? undefined};
    if (this.mode === 'effect') await this.effectCommand('update', body);
    else await this.api('update', body);
    this.revision++;
  }
  frame(rgb) {
    if (!(this.ready && this.active && this.claimed && this.pageOwnsWriter && !this.stopInFlight &&
          !this.exitInFlight && !this.stopped && this.mode === 'canvas' && this.supports('canvas'))) return false;
    if (this.frameBusy) { this.skipped++; return false; }
    this.frameBusy = true;
    const originalTime = Date.now(), sequence = ++this.sequence;
    const instanceId = this.selected.instance_id, streamId = this.status.led?.stream_id;
    this.lastFrame = rgb.slice();
    this.api('frame', {rgb:[...rgb], sequence:String(sequence), created_at_unix_ms:String(originalTime),
      instance_id:instanceId, stream_id:streamId}).then(result => {
      if(this.selected?.instance_id !== instanceId || this.status.led?.stream_id !== streamId)return;
      if (result.sent !== undefined) this.sent = result.sent;
      if (result.skipped !== undefined) this.skipped = result.skipped;
    }).catch(error => {
      if(!this.active || this.selected?.instance_id !== instanceId || this.status.led?.stream_id !== streamId)return;
      this.active = false; this.note(error); this.changed();
    }).finally(() => { this.frameBusy = false; });
    return true;
  }
  async pulse(period_ms, depth_percent) {
    await this.effectCommand('pulse', {period_ms, depth_percent, instance_id:this.selected.instance_id,
      expected_writer_id:this.writerId ?? undefined});
  }
  async stop(cause = 'click') {
    if (this.stopInFlight) return this.stopInFlight;
    if (!this.selected || !this.pageOwnsWriter || (cause !== 'click' && !this.exitOwner)) return;
    const owner = this.exitOwner ?? {instance_id:this.selected.instance_id};
    this.stopInFlight = this.api('stop', owner, cause);
    this.changed();
    try { return await this.stopInFlight; }
    finally { this.stopInFlight = null; this.changed(); }
  }
  async exit(cause) {
    if (this.exitInFlight) return this.exitInFlight;
    const start = this.startInFlight;
    if (!this.exitOwner && !start) return;
    const exiting = (async () => {
      // A live page may still get the START reply after it becomes hidden.
      // The server timeout covers a closed page that cannot get this reply.
      if (!this.exitOwner && start) await start.catch(() => {});
      if (this.exitOwner) return this.stop(cause);
    })();
    this.exitInFlight = exiting;
    try { return await exiting; }
    finally { this.exitInFlight = null; this.changed(); }
  }
  disconnect() {
    this.stopped = true;
    clearInterval(this.timer);
    return this.exit('pagehide');
  }
}
