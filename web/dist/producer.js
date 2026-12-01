// File version: 0.3.68
// SPDX-License-Identifier: MIT
// Browser transport for the local producer. MQTT credentials stay in Python.
import {connectionState} from './connection-state.js';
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
  if (error?.code === 'NO_WRITER' && error.studio_operation === 'start' && !cleanup)
    return t('resultRef', t('startWriterUnconfirmed'), error.code);
  if (error?.code === 'LED_ORIGINAL_RESULT_PENDING' && !cleanup) {
    const original = error.result?.result?.original_operation?.operation;
    return original ? errorText(error) + ' · ' + t('operation', original) : errorText(error);
  }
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
  const start = record.start_receipt;
  return {receipt:describeResult(label, result),
    ...(start && {start:describeResult(resultStatus(record.start_status), start, start.command_id || start.request_id)}),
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

function localError(code) {
  return Object.assign(Error(errorText({code})), {code});
}

export function settingsNotice(state) {
  if (state === 'unconfigured') return 'chooseSettings';
  if (state === 'requires_validation') return 'checkingSettings';
  return 'settingsUnavailable';
}

const routeNotices = new Map([
  ['receiver_unavailable', 'wirelessReceiverUnavailable'],
  ['receiver_reconnecting', 'wirelessReceiverReconnecting'],
  ['different_network', 'wirelessDifferentNetwork'],
]);

export function outputRouteStatus(device) {
  const access = device?.network?.access ?? {};
  if (!Object.hasOwn(access, 'control_block_reason') && !Object.hasOwn(access, 'wireless_receiver')) {
    return {notice:routeNotices.get(device?.studio_output_route_blocker),
      receiverId:device?.connection?.via_device_id};
  }
  const receiver = access.wireless_receiver;
  let notice = 'controlRouteUnknown';
  if (access.mode === 'unknown' || (access.mode === 'wireless' && access.mode_saved !== true)) {
    notice = 'controlModeUnverified';
  } else if (access.mode === 'wireless' && access.current_control_path === 'none' && access.business_ready === false) {
    const reason = access.control_block_reason;
    notice = reason === 'receiver_unavailable' && receiver?.state === 'not_ready'
      ? 'wirelessReceiverNotReady' : routeNotices.get(reason) ?? notice;
  }
  return {notice, receiverId:receiver?.device_id};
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
    this.playbackRequested = false;
    this.stopRequested = false;
    this.linkMemory = new Map(); this.linkState = 'disconnected';
    if (!previewOnly) this.timer = setInterval(() => this.poll(), 500);
  }
  changed() { this.dispatchEvent(new Event('change')); }
  // Label only (D4). Without a current row (no lamp, Finnox offline, Studio
  // unreachable) the lamp counts as unseen, so its next route starts a new 3 s.
  observeLink(row) {
    if (!row) this.linkMemory.clear();
    this.linkState = row ? connectionState(row, performance.now(), this.linkMemory) : 'disconnected';
  }
  note(text) { this.dispatchEvent(new CustomEvent('note', {detail:text})); }
  async api(path, body, exitCause) {
    const headers = {};
    // A live background tab still owns its writer. The server expires the
    // writer only if this page actually stops delivering heartbeats.
    const heartbeat = path === 'status' && !this.stopped && !this.stopInFlight && !this.exitInFlight;
    if (this.pageId && (heartbeat || path === 'start' || path === 'resume' || path === 'stop'))
      headers['X-Studio-Page'] = this.pageId;
    if (this.pageId && heartbeat && this.playbackRequested)
      headers['X-Studio-Playback-Intent'] = 'play';
    if (exitCause) headers['X-Studio-Exit'] = exitCause;
    let response, value;
    try {
      response = await fetch('/api/' + path, body === undefined ? {cache:'no-store', headers} : {
        method:'POST', headers:{...headers,'Content-Type':'application/json'}, body:JSON.stringify(body),
        keepalive:Boolean(exitCause)
      });
    } catch { throw localError('STUDIO_HTTP_UNREACHABLE'); }
    try { value = await response.json(); }
    catch { throw localError('STUDIO_HTTP_ERROR'); }
    if (!value || typeof value !== 'object') throw localError('STUDIO_HTTP_ERROR');
    if (!response.ok) {
      if (!value.error?.code) throw localError('STUDIO_HTTP_ERROR');
      const error = Error(errorMessage(value.error));
      error.code = value.error?.code; error.detail = value.error; throw error;
    }
    if (value.schema === 'finnox.led.producer/1' && value.service && value.features) this.adopt(value);
    else if (path === 'status') throw localError('STUDIO_HTTP_ERROR');
    return value;
  }
  adopt(value) {
    const revision = BigInt(value.snapshot_revision ?? 0);
    if (revision < (this.snapshotRevision ?? 0n)) return;
    this.snapshotRevision = revision;
    const previous = this.selected?.instance_id, reattaching = this.reattachingUid;
    const previousNotice = outputRouteStatus(this.selected).notice;
    const previouslyConfigured = Boolean(this.driverSettings);
    this.service = value.service; this.selected = value.selected; this.devices = value.devices;
    this.connected = value.service.connected; this.online = value.service.online;
    const driver = value.driver_settings;
    const output = driver?.effective;
    const access = value.selected?.network?.access ?? {};
    this.route = access.current_control_path ?? value.route;
    this.driverSettings = this.connected && this.online && value.ready === true && this.selected &&
      output?.mode === 'frame' && [25, 50].includes(output.fps) &&
      (driver.instance_id == null || driver.instance_id === this.selected.instance_id) &&
      (driver.state == null || driver.state === 'active') ? driver : null;
    this.driverSettingsState = value.driver_settings_state;
    this.adapterDetailsPending = value.adapter_details_pending === true;
    this.frameSettingsRequired = value.frame_settings_required === true || output?.mode === 'effect';
    this.reattachingUid = value.reattaching_uid;
    this.resumeState = value.browser_resume?.state;
    if (value.browser_resume?.token) this.resumeToken = value.browser_resume.token;
    this.activeControlApi = value.active_control_api === true;
    this.active = Boolean(value.active && this.driverSettings); this.claimed = Boolean(value.claimed);
    this.writerId = value.writer_id; this.sent = value.sent; this.skipped = value.skipped;
    this.pageOwnsWriter = value.browser_page === undefined || value.browser_page === this.pageId;
    this.exitOwner = this.pageOwnsWriter && value.writer_id && this.selected?.instance_id ?
      {instance_id:this.selected.instance_id, expected_writer_id:value.writer_id} : null;
    this.capabilities = {canvas:value.features?.canvas === true};
    this.missing = value.missing;
    this.settings = value.settings;
    this.lastAck = value.last_result || {};
    this.lastCommand = value.last_command || {};
    const release=this.lastRelease=value.last_release;
    this.routeShutdown=value.route_shutdown;
    const stop=this.routeShutdown ?? release, led=this.selected?.led;
    const sameDevice=stop?.uid && stop.uid===this.selected?.uid && stop.instance_id===this.selected.instance_id &&
      stop.service_instance===value.service.service_instance && this.connected && this.online;
    const writer=sameDevice && led ? (led.writer===null ? {writer_id:null} :
      led.writer?.writer_id ? {writer_id:led.writer.writer_id} : null) : null;
    this.stopWriter = writer;
    this.observeLink(this.connected && this.online ? value.selected : null);
    this.status = {ready:value.ready, fixture:value.selected?.fixture,
      light:value.selected?.light, led:value.selected?.led, connection:value.selected?.connection,
      error:value.error,
      hardware_online:value.selected?.fixture === false &&
        (value.selected?.led?.native?.status_valid === true || value.selected?.light?.valid === true)};
    const verifiedSuccessor=release?.readback_path==='verified_wireless_route' &&
      previous===release.instance_id && this.selected?.instance_id===release.readback?.instance_id;
    const routeNotice = outputRouteStatus(this.selected).notice;
    if (this.reattachingUid && !this.ready && (!reattaching || (routeNotice && !previousNotice)))
      this.note(routeNotice ? null : 'reconnectLamp');
    else if (this.reattachingUid && this.ready && this.driverSettings && !previouslyConfigured)
      this.note(this.supports(this.mode) ? 'rejoined' : null);
    else if (this.reattachingUid && this.ready && !this.driverSettings &&
             (!reattaching || previous !== this.selected?.instance_id || previouslyConfigured))
      this.note(null);
    else if (!this.reattachingUid && previous && previous !== this.selected?.instance_id && !verifiedSuccessor)
      this.note(this.ready && this.supports(this.mode) ? 'selectionChanged' : null);
    this.changed();
  }
  async connect() {
    this.stopped = false;
    await this.api('catalog', {});
    this.note(null);
  }
  async select(deviceId) {
    this.playbackRequested = false;
    await this.api('select', {device_id:deviceId});
    this.note(null);
  }
  async poll() {
    if (this.polling || this.stopped) return;
    this.polling = true;
    try {
      await this.api('status');
      if (this.statusPollFailed) {
        this.statusPollFailed = false;
        this.note(this.reattachingUid && this.ready && this.supports(this.mode) ? 'rejoined' : null);
        this.changed();
      }
    }
    catch (error) {
      this.connected = this.active = this.claimed = false;
      this.observeLink(null);
      this.driverSettings = null;
      this.stopWriter = null;
      this.status = {...this.status, error:null};
      this.statusPollFailed = true;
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
  get mode() { return this.driverSettings ? 'canvas' : null; }
  get canCancelResume() {
    return this.playbackRequested && Boolean(this.resumeToken && (this.resumeState || this.resuming));
  }
  resumeFromFreshFrame(settings) {
    if (this.canCancelResume && this.resumeState === 'ready' && this.ready && !this.active &&
        this.supports(this.mode) && !this.otherOwner && !this.startInFlight && !this.stopInFlight &&
        !this.exitInFlight && !this.stopped) {
      this.resumeState = null;
      void this.start(settings, {resume:true}).catch(error => this.note(error));
    }
  }
  async start(settings, {resume=false}={}) {
    if (!this.ready || this.stopped || this.exitInFlight) throw localError('DEVICE_UNAVAILABLE');
    if (this.active || this.startInFlight || this.stopInFlight) throw localError('OUTPUT_ACTIVE');
    if (!this.supports(this.mode)) throw localError('LED_SETTINGS_NOT_ACTIVE');
    const instanceId = this.selected.instance_id, admission = this.driverSettings;
    this.playbackRequested = true;
    this.stopRequested = false;
    this.resuming = resume;
    this.starting = this.mode;
    // Capture START independently of delayed edits and change listeners.
    const start = this.api(resume ? 'resume' : 'start',
      {settings, instance_id:instanceId, settings_revision:admission.revision});
    this.startInFlight = start;
    this.changed();
    try {
      await start;
      this.revision++;
    } catch (error) {
      this.playbackRequested = false;
      if (error.detail) error.detail = {...error.detail, studio_operation:'start'};
      throw error;
    } finally {
      this.resuming = false;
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
    const body = {settings, instance_id:this.selected.instance_id,
      settings_revision:this.driverSettings.revision,
      expected_writer_id:this.writerId ?? undefined};
    await this.api('update', body);
    this.revision++;
  }
  frame(rgb, createdAt=Date.now()) {
    if (!(this.ready && this.active && this.claimed && this.pageOwnsWriter && !this.stopInFlight &&
          !this.exitInFlight && !this.stopped && !this.stopRequested &&
          this.mode === 'canvas' && this.supports('canvas'))) return false;
    const instanceId = this.selected.instance_id, streamId = this.status.led?.stream_id;
    // One HTTP frame per current stream. A late reply from the retired
    // attachment cannot delay or unlock its successor. Render supplies the
    // latest complete paint; no image from the interruption is buffered.
    const pending = this.framePending;
    if (pending && pending.instanceId === instanceId && pending.streamId === streamId) {
      this.skipped++; return false;
    }
    const flight = {instanceId, streamId};
    this.framePending = flight;
    const sequence = ++this.sequence;
    this.lastFrame = rgb.slice();
    this.api('frame', {rgb:[...rgb], sequence:String(sequence), created_at_unix_ms:String(createdAt),
      instance_id:instanceId, stream_id:streamId}).then(result => {
      if(this.selected?.instance_id !== instanceId || this.status.led?.stream_id !== streamId)return;
      if (result.sent !== undefined) this.sent = result.sent;
      if (result.skipped !== undefined) this.skipped = result.skipped;
    }).catch(error => {
      if(!this.active || this.selected?.instance_id !== instanceId || this.status.led?.stream_id !== streamId)return;
      this.active = false; this.note(error); this.changed();
    }).finally(() => { if (this.framePending === flight) this.framePending = null; });
    return true;
  }
  async stop(cause = 'click') {
    if (this.stopInFlight) return this.stopInFlight;
    const cancel = this.canCancelResume;
    this.playbackRequested = false;
    this.stopRequested = true;
    if (!cancel && (!this.selected || !this.pageOwnsWriter || (cause !== 'click' && !this.exitOwner))) return;
    this.startEdit = null;
    const owner = cancel ? {cancel_playback:this.resumeToken} : this.exitOwner ?? {instance_id:this.selected.instance_id};
    this.stopInFlight = this.api('stop', owner, cause);
    this.changed();
    try { return await this.stopInFlight; }
    finally { this.stopInFlight = null; this.changed(); }
  }
  async exit(cause) {
    if (this.exitInFlight) return this.exitInFlight;
    if (this.canCancelResume) return this.stop(cause);
    const start = this.startInFlight;
    if (!this.exitOwner && !start) return;
    this.startEdit = null;
    const exiting = (async () => {
      // A cached page may still get the START reply after navigation.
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
