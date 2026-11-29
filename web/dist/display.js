// File version: 0.3.60
// SPDX-License-Identifier: MIT
import {hasText, t} from './i18n.js';
import {luminance,RAINBOW_LUMINANCE} from './rainbow.js';
// Convert LED intensity to screen sRGB, only for display. Never alter MQTT RGB.
export function pwmLevel(level,transfer='linear') {
  const value=Math.max(0,Math.min(255,Math.round(level)));
  return transfer==='gamma2'?Math.floor((value*value+127)/255):value;
}
export function displayLevel(level,transfer='linear') {
  const light=pwmLevel(level,transfer)/255;
  const srgb=light<=.0031308?12.92*light:1.055*Math.pow(light,1/2.4)-.055;
  return Math.round(255*srgb);
}
export function displayFrame(rgb,transfer='linear') {
  return Uint8ClampedArray.from(rgb,value=>displayLevel(value,transfer));
}

// Percentage format unchanged (D4 does not adopt LS-05). A reading the service
// marks stale, or a valid one older than max_age_ms, is "out of date" rather
// than "unknown"; never-observed, invalid or future readings stay unknown.
export function batteryPercent(battery, now=Date.now()) {
  const percent=battery?.percent, observed=Number(battery?.observed_at_unix_ms);
  const age=now-observed, ttl=battery?.max_age_ms;
  const seen=Number.isSafeInteger(observed) && observed>0 && Number.isFinite(ttl);
  if (battery?.valid===true && Number.isInteger(percent) && percent>=0 && percent<=100 && seen && age>=0 && age<=ttl)
    return `${percent}%`;
  return battery?.level==='stale' || (battery?.valid===true && seen && age>ttl) ? t('battery.stale') : t('unknown');
}

// Control-row label key, or null for "—". A lamp that is selected but not ready
// has no claimable writer: "Awaiting settings" would point at Device Manager
// although the settings are still applied (LS-11).
export function ownerKey(producer, supported) {
  if (producer.claimed && producer.pageOwnsWriter) return 'thisStudio';
  if (producer.selected && !producer.ready && !producer.otherOwner) return null;
  return producer.otherOwner ? 'otherStudio' : supported ? 'available' : 'awaitingSettings';
}

// Device badge key. producer.linkState comes from connection-state.js (D4):
// no route -> "Not connected"; a route younger than 3 s -> "Checking connection
// stability". Other reasons a lamp is not ready (disabled, wrong route, missing
// capability) stay "Lamp unavailable" and take precedence over the 3 s wait.
export function fullUid(value) {
  return typeof value === 'string' && /^[0-9a-f]{24}$/i.test(value) ? value : null;
}

export function uidSummaries(values) {
  const uids = [...new Set(values.map(value => fullUid(value)?.toUpperCase()).filter(Boolean))];
  const summaries = new Map(uids.map(uid => {
    let length = 8;
    while (length < uid.length && uids.some(other => other !== uid && other.startsWith(uid.slice(0, length))))
      length += 2;
    return [uid, uid.slice(0, length)];
  }));
  return value => summaries.get(fullUid(value)?.toUpperCase());
}

export function lampName(device) {
  if (device.local_alias) return device.local_alias;
  const uid = fullUid(device.uid)?.toUpperCase();
  const name = device.name || '';
  if (uid && fullUid(name)?.toUpperCase() === uid) return '';
  // A cached Manager catalog can carry the former generated name.
  const generated = /^(LED Module|LED 模块)(?: ([0-9a-f]{6,24}))?$/i.exec(name);
  if (generated) {
    const fragment = generated[2]?.toUpperCase();
    if (!fragment || !uid || uid.startsWith(fragment) || (fragment.length === 6 && uid.endsWith(fragment)))
      return t('lamp');
  }
  return name;
}

export function receiverUid(device, receiverId) {
  if (!receiverId) return null;
  const encoded = /^receiver_([0-9a-f]{24})$/i.exec(receiverId)?.[1];
  const membership = device?.network?.membership;
  const reported = membership?.host_device_id === receiverId ? fullUid(membership.host_uid) : null;
  if (reported && encoded && reported.toUpperCase() !== encoded.toUpperCase()) return null;
  return reported ?? encoded ?? null;
}

export function lampBadge(producer, status) {
  if (producer.reattachingUid && !producer.ready) return 'reconnectLamp';
  if (!producer.selected) return 'selectLamp';
  const link = producer.linkState ?? 'disconnected';
  if (link === 'disconnected') return 'net.notConnected';
  if (!status.ready) return 'lampUnreachable';
  if (link === 'confirming') return 'net.confirming';
  return status.fixture ? 'fixture' : status.hardware_online ? 'lampOnline' : 'statusPending';
}

function count(value) {
  if (typeof value === 'string' && /^[0-9]{1,20}$/.test(value)) return value;
  return Number.isSafeInteger(value) && value >= 0 ? value.toLocaleString() : null;
}

function evidencedCount(value) {
  const result = count(value);
  return result && /[1-9]/.test(result) ? result : null;
}

export function frameDelivery(counters) {
  const lowerBound = evidencedCount(counters?.slave_mcu_admitted_lower_bound);
  const received = count(counters?.slave_mcu_admitted) ?? (lowerBound === null ? t('unknown') : `≥${lowerBound}`);
  const replaced = count(counters?.slave_display_replaced) ?? t('unknown');
  // Finnox counts matched electrical proofs. Zero proofs supplies no
  // measurement of how many frames the matrix actually emitted.
  const output = evidencedCount(counters?.physical_output) ?? t('unknown');
  return {received, replaced, output};
}

export function nativeOutputStatus(led, starting) {
  if (starting) return t('waitingFirst');
  const frame = led?.last_frame, output = led?.last_verified_output;
  if (led?.mode === 'frame' && led.physical_output_verified === true &&
      frame?.physical_output_verified === true && frame.sequence != null &&
      frame.sequence === output?.sequence && frame.record?.native_sequence != null &&
      frame.record.native_sequence === output.native_sequence) return t('outputVerified');
  if (led?.mode === 'frame' && led.stream_id) {
    const counters = led.counters;
    if (evidencedCount(counters?.slave_mcu_admitted) || evidencedCount(counters?.slave_mcu_admitted_lower_bound))
      return t('lampReceived');
    if (evidencedCount(counters?.driver_submitted)) return t('driverSent');
  }
  if (led?.startup_phase === 'waiting_for_first_frame') return t('waitingFirst');
  return null;
}

export function outputFaultText(fault) {
  if (!fault?.id || !fault.boot || !fault.observed_at_unix_ms ||
      !['active','recovered'].includes(fault.state) || !Array.isArray(fault.kinds) || !fault.kinds.length) return null;
  const labels = fault.kinds.map(kind => t(hasText(kind) ? kind : 'faultUnknown'));
  return [fault.state==='recovered'?t('faultCleared'):t('faultActive'), ...labels].join(' · ');
}

export function visualPreview(rgb) {
  // Fixed presentation curve shared by both previews, independent of lamp level.
  // Lift sparse/soft tail pixels without normalizing away their eventual fade.
  const out=new Uint8ClampedArray(rgb.length);
  for(let i=0;i<rgb.length;i+=3) {
    let color=Array.from(rgb.slice(i,i+3),value=>value/255);
    const y=luminance(color);
    if(y===0)continue;
    const target=Math.min(1,RAINBOW_LUMINANCE*Math.sqrt(y/RAINBOW_LUMINANCE));
    color=color.map(value=>value*target/y);
    const peak=Math.max(...color);
    if(peak>1) {
      // Reduce chroma toward grey while preserving the desired luminance.
      const chroma=(1-target)/(peak-target);
      color=color.map(value=>target+(value-target)*chroma);
    }
    color.forEach((value,c)=>{out[i+c]=displayLevel(value*255);});
  }
  return out;
}
