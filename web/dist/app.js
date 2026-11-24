// File version: 0.3.36
// SPDX-License-Identifier: MIT
import {errorMessage, firstTemplateReceipt, Producer} from './producer.js';
import {Comet, effectFrame, sampleFrame, scaleFrame, softenColors} from './canvas.js';
import {batteryPercent, frameDelivery, nativeOutputStatus, outputFaultText, visualPreview} from './display.js';
import {language, setLanguage, t} from './i18n.js';

const $ = id => document.getElementById(id);
const previewOnly = new URLSearchParams(location.search).get('preview') === '1';
const producer = new Producer(undefined, {previewOnly}), comet = new Comet();
const canvas=$('drawing'), ctx=canvas.getContext('2d'), matrix=$('matrix'), mx=matrix.getContext('2d');
const source=document.createElement('canvas'); source.width=source.height=64;
const sourceCtx=source.getContext('2d'), image=new ImageData(64,64);
let configTimer, sendTimer, lastTick=performance.now(), elapsed=0, latest=new Uint8Array(192);
let preview=new Uint8Array(192), selectedPixel=null, notice=previewOnly ? null : 'waitFinnox';
let senderPeriod=null;
const colors = id => $(id).value.slice(1).match(/../g).map(h=>parseInt(h,16));
function settings() {
  return {effect:$('effect').value, color:colors('color'), color2:colors('color2'),
    brightness:+$('brightness').value, period_ms:+$('period').value, transition_ms:+$('transition').value,
    direction:+$('direction').value, form:+$('form').value, palette:'custom',
    keep_phase:$('keep-phase').checked};
}
function formValid(pulse = false) {
  const ids = pulse ? ['pulse-period','pulse-depth'] : producer.mode === 'effect' ? ['period','transition','form'] : [];
  return ids.every(id => {
    const input = $(id);
    if (input.disabled) return true;
    input.setCustomValidity('');
    if (input.value === '' || !input.validity.valid)
      input.setCustomValidity(t(input.validity.badInput || input.validity.stepMismatch ? 'numberInvalid' : 'numberRange', input.min, input.max));
    return input.reportValidity();
  });
}
function notify(value) { notice=value; renderNotice(); }
function renderNotice() {
  const error = notice instanceof Error ? notice.detail ?? notice : producer.status.error;
  $('notice').textContent = error ? errorMessage(error) : notice ? t(notice) : '';
}
function translatePage(value) {
  document.documentElement.lang = setLanguage(value);
  $('language').value = language();
  for (const element of document.querySelectorAll('[data-i18n]')) element.textContent = t(element.dataset.i18n);
  for (const element of document.querySelectorAll('[data-i18n-aria]')) element.setAttribute('aria-label', t(element.dataset.i18nAria));
  for (const input of document.querySelectorAll('input[type=number]')) input.setCustomValidity('');
  renderStatus();
}
const show = value => value == null ? '—' : value.toLocaleString(language());
function renderStatus() {
  const p=producer, s=p.status, mode=p.mode, supported=p.supports(mode);
  const driver=p.driverSettings, output=driver?.effective, led=s.led?.template ?? s.led;
  const effectMode = p.displayMode === 'effect';
  $('broker-badge').textContent=t(previewOnly ? 'previewOnly' : p.connected && p.online ? 'online' : 'offline');
  $('broker-badge').classList.toggle('good',p.connected && p.online);
  $('device-badge').textContent=t(p.reattachingUid && !p.ready ? 'reconnectLamp' : !p.selected ? 'selectLamp' :
    !s.ready ? 'lampUnreachable' : s.fixture ? 'fixture' : s.hardware_online ? 'lampOnline' : 'statusPending');
  $('device-badge').hidden=previewOnly || !p.online;
  $('device-badge').classList.toggle('good',Boolean(p.ready && s.hardware_online));
  $('driver-mode').textContent=output ? t(mode === 'effect' ? 'effects' : 'frames') : '—';
  $('driver-fps').textContent=output ? show(output.fps)+' Hz' : '—';
  $('driver-period').textContent=output ? show(output.period_us)+' µs' : '—';
  $('reservation-row').hidden=output?.reservation == null;
  $('driver-reservation').textContent=output?.reservation == null ? '' : t(s.fixture ? 'fixture' : 'available');
  $('driver-revision').textContent=driver?.revision ?? '—';
  $('driver-observed').textContent=driver ? new Date(Number(driver.observed_at_unix_ms)).toLocaleString(language()) : '—';
  $('battery-percent').textContent=p.connected && p.online && s.fixture===false ? batteryPercent(p.selected?.battery) : t('unknown');
  const route=p.route==='wireless' ? t('wireless') : p.route==='usb' ? 'USB' : '';
  $('owner').textContent=p.claimed&&p.pageOwnsWriter ? [t('thisStudio'),route].filter(Boolean).join(' · ') :
    t(p.otherOwner ? 'otherStudio' : supported ? 'available' : 'awaitingSettings');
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
  $('mcu-frames').textContent=p.selected?.connection?.via_device_id || '—';
  const brightness = led?.mode==='frame' ? p.settings?.brightness : led?.desired_effect?.brightness ??
    (led?.pulse ? led?.estimated_brightness : led?.brightness);
  $('mcu-outputs').textContent=brightness == null ? '—' : show(brightness)+' / 255';

  scheduleSender(p.active && mode==='canvas' && supported ? output.period_us : null);
  const nativeStatus=s.fixture===false && p.ready && (p.starting || p.active) ?
    nativeOutputStatus(led,Boolean(p.starting)) : null;
  const applied=p.lastCommand?.status==='APPLIED' && p.lastCommand?.device_applied===true;
  const verified=nativeStatus===t('outputVerified');
  $('live').textContent=t(verified ? 'outputVerified' : p.active && s.fixture ? 'fixture' : 'preview');
  $('live').classList.toggle('on',verified);
  $('output-state').textContent=previewOnly || verified ? '' : nativeStatus ?? t(!p.active ? 'notStarted' :
    s.fixture ? 'simulatedOutput' : applied ? 'requestApplied' : 'requestSubmitted');
  const shutdown=p.shutdown;
  const first = effectMode ? firstTemplateReceipt(p.firstTemplate) : null;
  $('first-template-row').hidden=!first;
  $('first-template-receipt').textContent=first ?? '';
  $('shutdown-status').hidden=!shutdown;
  $('shutdown-receipt').textContent=shutdown?.receipt ?? '';
  $('shutdown-readback').textContent=shutdown?.readback ?? '';
  const fault=p.connected && p.online && s.fixture===false ? outputFaultText(s.led?.native?.output_fault) : null;
  $('output-fault').hidden=!fault;
  $('output-fault').textContent=fault ?? '';

  $('start').disabled=!p.ready || p.active || Boolean(p.starting || p.stopInFlight || p.exitInFlight) || !supported || p.otherOwner;
  $('stop').disabled=!p.ready || !p.pageOwnsWriter || p.stopInFlight || !(p.active || p.claimed);
  $('pulse-controls').hidden=!effectMode || !p.capabilities.pulse;
  $('pulse').disabled=!(p.active && p.pageOwnsWriter && !p.stopInFlight && p.capabilities.pulse && mode === 'effect' && p.ready);
  $('effect-controls').hidden=!effectMode;
  $('comet-controls').hidden=effectMode;
  canvas.classList.toggle('effect-preview',effectMode);
  const transition=$('transition');
  transition.max=effectMode ? p.selected?.led_profile?.template_transition_max_ms ?? 10000 : 10000;
  transition.disabled=Number(transition.max)===0;
  if(+transition.value>+transition.max)transition.value=transition.max;
  const effect=$('effect'), kinds=p.selected?.led_profile?.effects;
  for(const option of effect.options) {
    option.hidden=effectMode && supported && Array.isArray(kinds) && !kinds.includes(option.value);
    option.disabled=option.hidden;
  }
  if(effect.selectedOptions[0]?.disabled)effect.value=[...effect.options].find(option=>!option.disabled)?.value ?? '';

  $('mode-note').textContent=p.reattachingUid && !p.ready ? t('reconnectLamp') :
    p.ready && !p.activeControlApi ? t('sdkUpdate') :
    !driver && p.ready ? t(p.reattachingUid ? 'newSettings' : 'chooseSettings') :
    effectMode && transition.disabled ? t('noTransition') : '';
  const signature=JSON.stringify([language(),p.devices?.map(d=>[d.id,d.name,d.uid,d.fixture])]);
  if($('light').dataset.catalog!==signature) {
    $('light').replaceChildren(new Option(t('selectLamp'),''));
    for(const d of p.devices || []) {
      const label = [d.name && d.name!==d.uid ? d.name : '',d.uid,d.fixture ? t('fixture') : ''].filter(Boolean);
      $('light').add(new Option(label.join(' · '),d.id));
    }
    $('light').dataset.catalog=signature;
  }
  $('light').value=p.selected?.id || '';
  $('light').disabled=p.active;
  $('canvas-title').textContent=t(effectMode ? 'effectTitle' : 'drawTitle');
  $('canvas-caption').textContent=effectMode ? '' : t('drawCaption');
  $('preview-note').textContent=t(p.active && p.settings?.brightness===0 ? 'zeroBrightness' : 'fixedPreview');
  renderNotice();
}
function scheduleSender(periodUs) {
  if (periodUs===senderPeriod) return;
  senderPeriod=periodUs;
  clearInterval(sendTimer);
  if (periodUs!==null) sendTimer=setInterval(()=>producer.frame(latest),periodUs/1000);
}
async function apply() {
  if (!formValid()) return;
  try { await producer.update(settings()); renderStatus(); }
  catch(error) { notify(error); }
}
for(const id of ['effect','brightness','color','color2','period','transition','direction','form','keep-phase']) {
  const edit = () => {
    $(id).setCustomValidity('');
    $('brightness-value').textContent=`${$('brightness').value} / 255`;
    clearTimeout(configTimer); configTimer=setTimeout(apply,100);
    renderStatus();
  };
  $(id).addEventListener('input',edit);
  $(id).addEventListener('change',edit);
}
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
  if(!formValid())return;
  clearTimeout(configTimer);
  try { await producer.start(settings()); notify(null); }
  catch(error) { notify(error); }
});
$('stop').addEventListener('click',async()=>{
  try {
    await producer.stop();
    notify('stopReturned');
  } catch(error) {notify(error);}
});
$('apply').addEventListener('click',()=>{clearTimeout(configTimer);notify(producer.active ? null : 'applyPreview');void apply();});
$('pulse').addEventListener('click',async()=>{
  if(formValid() && formValid(true)){
    try {
      clearTimeout(configTimer);await producer.update(settings());
      await producer.pulse(+$('pulse-period').value,+$('pulse-depth').value);
      notify('dipSubmitted');
    } catch(error) {notify(error);}
  }
});
$('clear').addEventListener('click',()=>comet.clear());
canvas.addEventListener('pointermove',event=>{
  if(producer.displayMode==='effect')return;
  const rect=canvas.getBoundingClientRect(),x=(event.clientX-rect.left)/rect.width*64,y=(event.clientY-rect.top)/rect.height*64;
  comet.move(x,y); $('coordinates').textContent=`X ${Math.min(63,Math.floor(x)).toString().padStart(2,'0')}   Y ${Math.min(63,Math.floor(y)).toString().padStart(2,'0')}`;
});
canvas.addEventListener('pointerdown',event=>{if(event.pointerType!=='mouse')canvas.setPointerCapture(event.pointerId);});
canvas.addEventListener('pointerleave',()=>{comet.leave();$('coordinates').textContent='X —   Y —';});
document.addEventListener('visibilitychange',()=>{
  if (document.hidden) void producer.exit('hidden').catch(error=>notify(error));
});
window.addEventListener('pagehide',event=>{
  const exit = event.persisted ? producer.exit('pagehide') : producer.disconnect();
  void exit.catch(()=>{});
});
producer.addEventListener('change',renderStatus);
producer.addEventListener('note',event=>notify(event.detail));
matrix.addEventListener('pointermove',event=>{
  const rect=matrix.getBoundingClientRect();
  selectedPixel=[Math.min(7,Math.max(0,Math.floor((event.clientX-rect.left)/rect.width*8))),
    Math.min(7,Math.max(0,Math.floor((event.clientY-rect.top)/rect.height*8)))];
});
matrix.addEventListener('pointerleave',()=>{selectedPixel=null;});
function drawMatrix(rgb) {
  preview=rgb.slice(); const encoded=visualPreview(rgb);
  mx.clearRect(0,0,256,256);
  for(let y=0;y<8;y++)for(let x=0;x<8;x++) {
    const at=(y*8+x)*3,c=[...encoded.slice(at,at+3)], px=x*32+3, py=y*32+3;
    mx.fillStyle='#1b2a3c';mx.beginPath();mx.roundRect(px,py,26,26,5);mx.fill();
    mx.fillStyle=`rgb(${c.join(',')})`;mx.strokeStyle='#31455e';
    mx.beginPath();mx.roundRect(px+1,py+1,24,24,4);mx.fill();mx.stroke();
  }
  if(selectedPixel) {
    const [x,y]=selectedPixel,at=(y*8+x)*3;
    $('pixel-level').textContent=`[${x},${y}] R ${latest[at]} · G ${latest[at+1]} · B ${latest[at+2]} / 255`;
  } else $('pixel-level').textContent=t('inspectPixel');
}
function draw(now) {
  const dt=Math.max(0,(now-lastTick)/1000);lastTick=now;elapsed+=dt;comet.advance(dt);
  const current=settings(), mode=producer.displayMode ?? 'canvas';
  if($('orbit').checked&&mode==='canvas')comet.move(31.5+24*Math.cos(elapsed*1.4),31.5+21*Math.sin(elapsed*1.9));
  const rgb=mode==='canvas'?comet.image():null;
  const sourceFrame=mode==='canvas'?softenColors(sampleFrame(rgb,255)):
    effectFrame({...current,brightness:255},elapsed);
  latest=scaleFrame(sourceFrame,current.brightness);
  const shown=visualPreview(rgb||sourceFrame);
  for(let y=0;y<64;y++)for(let x=0;x<64;x++) {
    const at=(y*64+x)*4,from=mode==='canvas'?(y*64+x)*3:(Math.floor(y/8)*8+Math.floor(x/8))*3;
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
