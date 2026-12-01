// File version: 0.3.66-rc.3
// SPDX-License-Identifier: MIT
import {errorMessage, outputRouteStatus, Producer, settingsNotice} from './producer.js';
import {Comet, sampleFrame, scaleFrame, softenColors} from './canvas.js';
import {pointerPosition, toWireFrame, viewportIndex} from './matrix-coordinates.js';
import {viewportAxes, viewportLayout} from './matrix-layout.js';
import {batteryPercent, frameDelivery, fullUid, lampBadge, lampName, nativeOutputStatus,
  outputFaultText, ownerKey, receiverUid, uidSummaries, visualPreview} from './display.js';
import {language, setLanguage, t} from './i18n.js';

const $ = id => document.getElementById(id);
const previewOnly = new URLSearchParams(location.search).get('preview') === '1';
const producer = new Producer(undefined, {previewOnly}), comet = new Comet();
const canvas=$('drawing'), ctx=canvas.getContext('2d'), matrix=$('matrix'), mx=matrix.getContext('2d');
const source=document.createElement('canvas'); source.width=source.height=64;
const sourceCtx=source.getContext('2d'), image=new ImageData(64,64);
let configTimer, sendTimer, lastTick=performance.now(), elapsed=0, latest=new Uint8Array(192);
let preview=new Uint8Array(192), selectedPixel=null, notice=previewOnly ? null : 'waitFinnox';
const frameLifetimeMs=200;
let senderPeriod=null, senderStream=null, latestPaint=null;
let editGeneration=0;
const settings = () => ({brightness:+$('brightness').value});
// Live regions are rewritten on every 250 ms render. Replace their text only
// when it differs so assistive technology does not re-announce unchanged text.
function setText(id, value) { const element=$(id); if (element.textContent!==value) element.textContent=value; }
function notify(value) { notice=value; renderNotice(); }
function renderNotice() {
  const error = notice instanceof Error ? notice.detail ?? notice : producer.status.error;
  setText('notice', error ? errorMessage(error) : notice ? t(notice) : '');
}
function translatePage(value) {
  document.documentElement.lang = setLanguage(value);
  $('language').value = language();
  for (const element of document.querySelectorAll('[data-i18n]')) element.textContent = t(element.dataset.i18n);
  for (const element of document.querySelectorAll('[data-i18n-aria]')) element.setAttribute('aria-label', t(element.dataset.i18nAria));
  renderStatus();
}
const show = value => value == null ? '—' : value.toLocaleString(language());
function renderUid(labelId, buttonId, uid, label=uid) {
  setText(labelId, label ?? '—');
  $(labelId).title=uid ?? '';
  $(buttonId).dataset.uid=uid ?? '';
  $(buttonId).hidden=!uid;
}
for (const id of ['copy-module-uid','copy-receiver-uid']) {
  $(id).addEventListener('click', async () => {
    const uid=$(id).dataset.uid;
    if (!uid) return;
    try {
      await navigator.clipboard.writeText(uid);
      notify('uidCopied');
    } catch {
      notify('uidCopyFailed');
    }
  });
}
function renderStatus() {
  const p=producer, s=p.status, mode=p.mode, supported=p.supports(mode);
  const driver=p.driverSettings, output=driver?.effective, led=s.led?.template ?? s.led;
  $('broker-badge').textContent=t(previewOnly ? 'previewOnly' : p.connected && p.online ? 'online' : 'offline');
  $('broker-badge').classList.toggle('good',p.connected && p.online);
  setText('device-badge', t(lampBadge(p, s)));
  $('device-badge').hidden=previewOnly || !p.online;
  $('device-badge').classList.toggle('good',Boolean(p.ready && s.hardware_online && p.linkState==='online'));
  $('driver-mode').textContent=output ? t('frames') : '—';
  $('driver-rate-label').textContent=t('frameRate');
  $('driver-fps').textContent=output ? show(output.fps)+' Hz' : '—';
  $('driver-period').textContent=output ? show(output.period_us)+' µs' : '—';
  $('reservation-row').hidden=output?.reservation == null;
  $('driver-reservation').textContent=output?.reservation == null ? '' : t(s.fixture ? 'fixture' : 'available');
  $('driver-revision').textContent=driver?.revision ?? '—';
  $('driver-observed').textContent=driver ? new Date(Number(driver.observed_at_unix_ms)).toLocaleString(language()) : '—';
  $('battery-percent').textContent=p.connected && p.online && s.fixture===false ? batteryPercent(p.selected?.battery) : t('unknown');
  const route=p.route==='wireless' ? t('wireless') : p.route==='usb' ? 'USB' : '';
  const owner=ownerKey(p, supported);
  $('owner').textContent=owner==='thisStudio' ? [t('thisStudio'),route].filter(Boolean).join(' · ') : owner ? t(owner) : '—';
  $('revision').textContent=show(p.lastCommand?.runtime_source_revision ?? led?.base_revision ?? s.light?.revision);
  $('sent').textContent=show(p.sent);
  $('driver-frame-label').textContent=t(s.fixture ? 'modelConsumed' : 'driverSubmitted');
  $('driver-frames').textContent=show(led?.counters?.accepted);
  $('driver-submitted').textContent=show(s.fixture ? led?.counters?.fixture_consumed : led?.counters?.driver_submitted);
  $('frame-delivery-row').hidden=s.fixture || led?.mode!=='frame';
  const delivery=frameDelivery(p.active && led?.stream_id ? led.counters : null);
  $('lamp-accepted').textContent=delivery.received;
  $('frame-replaced').textContent=delivery.replaced;
  $('output-proofs').textContent=delivery.output;
  $('buffer').textContent=p.capabilities.canvas ? show(led?.pending_frames)+' / 1' : '—';
  const {notice:routeNotice, receiverId} = outputRouteStatus(p.selected);
  const catalog=p.devices ?? [];
  const connectedReceiver=p.connected && p.online ? receiverUid(p.selected,receiverId) : null;
  const receiverSummary=uidSummaries([connectedReceiver,
    ...catalog.map(d=>receiverUid(d,outputRouteStatus(d).receiverId))]);
  renderUid('mcu-frames','copy-receiver-uid',connectedReceiver,receiverSummary(connectedReceiver));
  renderUid('module-uid','copy-module-uid',fullUid(p.selected?.uid));
  const brightness = led?.mode === 'frame' ? p.settings?.brightness : null;
  $('mcu-outputs').textContent=brightness == null ? '—' : show(brightness)+' / 255';

  scheduleSender(p.active && mode==='canvas' && supported ? output.period_us : null, s.led?.stream_id);
  const nativeStatus=s.fixture===false && p.ready && (p.starting || p.active) ?
    nativeOutputStatus(led,Boolean(p.starting)) : null;
  const applied=p.lastCommand?.status==='APPLIED' && p.lastCommand?.device_applied===true;
  const verified=nativeStatus===t('outputVerified');
  $('live').textContent=t(verified ? 'outputVerified' : p.active && s.fixture ? 'fixture' : 'preview');
  $('live').classList.toggle('on',verified);
  $('output-state').textContent=previewOnly || verified ? '' : nativeStatus ?? t(!p.active ? 'notStarted' :
    s.fixture ? 'simulatedOutput' : applied ? 'requestApplied' : 'requestSubmitted');
  const shutdown=p.shutdown;
  $('shutdown-status').hidden=!shutdown;
  $('shutdown-start-row').hidden=!shutdown?.start;
  $('shutdown-start-receipt').textContent=shutdown?.start ?? '';
  $('shutdown-receipt').textContent=shutdown?.receipt ?? '';
  $('shutdown-readback').textContent=shutdown?.readback ?? '';
  const fault=p.connected && p.online && s.fixture===false ? outputFaultText(s.led?.native?.output_fault) : null;
  $('output-fault').hidden=!fault;
  setText('output-fault', fault ?? '');

  $('start').disabled=!p.ready || p.active ||
    Boolean(p.starting || p.stopInFlight || p.exitInFlight) || !supported || p.otherOwner;
  $('stop').disabled=Boolean(p.stopInFlight) || (!p.canCancelResume &&
    (!p.connected || !p.online || !p.pageOwnsWriter || !(p.exitOwner || (p.ready && (p.active || p.claimed)))));
  const waitingForRoute = p.connected && p.online && !p.ready;
  const modeNotice = p.service && !p.statusPollFailed && (!p.connected || !p.online) ? 'finnoxUnavailable' :
    p.canCancelResume ? 'resumePending' :
    p.online && p.connected && p.adapterDetailsPending ? 'adapterDetailsPending' :
    waitingForRoute && routeNotice ? routeNotice :
    waitingForRoute && p.reattachingUid ? 'reconnectLamp' :
    waitingForRoute && p.selected ? 'controlRouteUnknown' :
    p.ready && !p.activeControlApi ? 'sdkUpdate' :
    p.connected && p.online && p.frameSettingsRequired ? 'frameSettingsRequired' :
    p.ready && driver && !supported ? 'capabilityError' :
    !driver && p.ready ? settingsNotice(p.driverSettingsState) : null;
  setText('mode-note', modeNotice ? t(modeNotice) : '');
  const signature=JSON.stringify([language(),catalog.map(d=>[d.id,d.name,d.local_alias,d.uid,d.fixture])]);
  if($('light').dataset.catalog!==signature) {
    $('light').replaceChildren(new Option(t('selectLamp'),''));
    const summary=uidSummaries(catalog.map(d=>d.uid));
    for(const d of catalog) {
      const label = [lampName(d),summary(d.uid),d.fixture ? t('fixture') : ''].filter(Boolean);
      const option = new Option(label.join(' · ') || t('lamp'),d.id);
      option.title=fullUid(d.uid) ?? '';
      $('light').add(option);
    }
    $('light').dataset.catalog=signature;
  }
  $('light').value=p.selected?.id || '';
  $('light').disabled=p.active;
  $('canvas-title').textContent=t('drawTitle');
  $('canvas-caption').textContent=t('drawCaption', t(`axis.${viewportAxes.x}`), t(`axis.${viewportAxes.y}`));
  $('preview-note').textContent=t(p.active && p.settings?.brightness===0 ? 'zeroBrightness' : 'fixedPreview');
  renderNotice();
}
function scheduleSender(periodUs, stream) {
  if (periodUs===senderPeriod && stream===senderStream) return;
  senderPeriod=periodUs;
  senderStream=stream;
  clearInterval(sendTimer);
  if (periodUs===null || !stream) return;
  // A new stream waits for the first complete render in its own window.
  let submitted=latestPaint;
  sendTimer=setInterval(()=>{
    const paint=latestPaint;
    if (!paint || paint===submitted || performance.now()-paint.monotonicMs>=frameLifetimeMs) return;
    if (producer.frame(toWireFrame(paint.rgb,viewportLayout),paint.createdAt)) submitted=paint;
  },periodUs/1000);
}
function cancelEdit() {
  clearTimeout(configTimer);
  ++editGeneration;
}
async function sendEdit(generation) {
  try {
    await producer.update(settings());
  } catch(error) { if(generation===editGeneration) notify(error); }
}
function changeBrightness() {
  $('brightness-value').textContent=`${$('brightness').value} / 255`;
  cancelEdit();
  if ((producer.active && producer.pageOwnsWriter) || producer.starting) {
    const generation=editGeneration;
    configTimer=setTimeout(()=>void sendEdit(generation),100);
  }
  renderStatus();
}
$('brightness').addEventListener('input',changeBrightness);
$('brightness').addEventListener('change',changeBrightness);
for(const id of ['diameter','decay','wavelength','color-period']) $(id).addEventListener('input',()=>{
  comet.radius=+$('diameter').value/2; comet.decay=+$('decay').value;
  comet.wavelength=+$('wavelength').value; comet.colorPeriod=+$('color-period').value;
  $('diameter-value').textContent=`${comet.radius*2} px`; $('decay-value').textContent=`${comet.decay.toFixed(2)} s`;
  $('wavelength-value').textContent=`${comet.wavelength} px`; $('color-period-value').textContent=`${comet.colorPeriod.toFixed(2)} s`;
});
$('connect').addEventListener('click',async()=>{
  try { await producer.connect(); }
  catch(error) { notify(error); }
});
$('light').addEventListener('change',async()=>{
  if(!$('light').value)return;
  try { await producer.select($('light').value); } catch(error) { notify(error); }
});
$('start').addEventListener('click',async()=>{
  cancelEdit();
  try { await producer.start(settings()); notify(null); }
  catch(error) { notify(error); }
});
$('stop').addEventListener('click',async()=>{
  cancelEdit();
  try {
    await producer.stop();
    notify('stopReturned');
  } catch(error) {notify(error);}
});
$('clear').addEventListener('click',()=>comet.clear());
function drawPointer(event) {
  const [column,row]=pointerPosition(canvas,event,64);
  comet.move(column,row);
  const {x,y}=viewportLayout[viewportIndex(column/8,row/8)];
  setText('coordinates',`X ${x} · Y ${y}`);
}
function leaveCanvas() {
  comet.leave();
  setText('coordinates','X — · Y —');
}
canvas.addEventListener('pointermove',drawPointer);
canvas.addEventListener('pointerdown',event=>{
  if(event.pointerType!=='mouse') canvas.setPointerCapture(event.pointerId);
  drawPointer(event);
});
canvas.addEventListener('pointerleave',leaveCanvas);
canvas.addEventListener('pointercancel',leaveCanvas);
window.addEventListener('pagehide',event=>{
  const exit = event.persisted ? producer.exit('pagehide') : producer.disconnect();
  void exit.catch(()=>{});
});
window.addEventListener('pageshow',event=>{
  if (event.persisted && !previewOnly) void producer.poll();
});
producer.addEventListener('change',renderStatus);
producer.addEventListener('note',event=>notify(event.detail));
function pickMatrixPixel(event) {
  selectedPixel=viewportIndex(...pointerPosition(matrix,event,8));
}
matrix.addEventListener('pointermove',pickMatrixPixel);
matrix.addEventListener('pointerdown',pickMatrixPixel);
matrix.addEventListener('pointerleave',()=>{selectedPixel=null;});
matrix.addEventListener('pointercancel',()=>{selectedPixel=null;});
function drawMatrix(rgb) {
  preview=rgb.slice(); const encoded=visualPreview(rgb);
  mx.clearRect(0,0,256,256);
  for(let y=0;y<8;y++)for(let x=0;x<8;x++) {
    const at=(y*8+x)*3,c=[...encoded.slice(at,at+3)], px=x*32+3, py=y*32+3;
    mx.fillStyle='#1b2a3c';mx.beginPath();mx.roundRect(px,py,26,26,5);mx.fill();
    mx.fillStyle=`rgb(${c.join(',')})`;mx.strokeStyle='#31455e';
    mx.beginPath();mx.roundRect(px+1,py+1,24,24,4);mx.fill();mx.stroke();
  }
  if(selectedPixel!==null) {
    const {x,y}=viewportLayout[selectedPixel],at=selectedPixel*3;
    setText('pixel-level',`(${x},${y}) · R ${latest[at]} · G ${latest[at+1]} · B ${latest[at+2]} / 255`);
  } else setText('pixel-level',t('inspectPixel'));
}
function draw(now) {
  const dt=Math.max(0,(now-lastTick)/1000);lastTick=now;elapsed+=dt;comet.advance(dt);
  if($('orbit').checked)comet.move(31.5+24*Math.cos(elapsed*1.4),31.5+21*Math.sin(elapsed*1.9));
  const rgb=comet.image();
  const sourceFrame=softenColors(sampleFrame(rgb,255));
  const current=settings();
  latest=scaleFrame(sourceFrame,current.brightness);
  latestPaint={rgb:latest,monotonicMs:performance.now(),createdAt:Date.now()};
  producer.resumeFromFreshFrame(current);
  const shown=visualPreview(rgb);
  for(let y=0;y<64;y++)for(let x=0;x<64;x++) {
    const from=(y*64+x)*3,at=(y*64+x)*4;
    for(let c=0;c<3;c++)image.data[at+c]=shown[from+c];
    image.data[at+3]=255;
  }
  sourceCtx.putImageData(image,0,0);ctx.imageSmoothingEnabled=false;ctx.drawImage(source,0,0,640,640);
  ctx.lineWidth=1;
  for(let i=1;i<64;i++) {
    ctx.strokeStyle=i%8===0?'#7291af38':'#7291af09';const at=i*10+.5;
    ctx.beginPath();ctx.moveTo(at,0);ctx.lineTo(at,640);ctx.moveTo(0,at);ctx.lineTo(640,at);ctx.stroke();
  }
  drawMatrix(sourceFrame);
  requestAnimationFrame(draw);
}
$('language').addEventListener('change', event => {
  translatePage(event.target.value);
  localStorage.setItem('led-studio-language', language());
});
$('connection').hidden=previewOnly;
$('device-status').hidden=previewOnly;
$('start').hidden=$('stop').hidden=previewOnly;
translatePage(localStorage.getItem('led-studio-language') ?? navigator.language);
requestAnimationFrame(draw);
setInterval(renderStatus,250);
if (!previewOnly) {
  try { await producer.connect(); }
  catch(error) { notify(error); }
}

// Public producer objects are useful to other application examples and browser QA.
window.ledStudio={producer,comet,get frame(){return latest.slice();},get previewFrame(){return preview.slice();}};
