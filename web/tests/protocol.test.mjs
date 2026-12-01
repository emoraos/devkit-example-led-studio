// File version: 0.3.68
// SPDX-License-Identifier: MIT
import test from 'node:test';
import assert from 'node:assert/strict';
import {setLanguage, t, hasText, errorText} from '../dist/i18n.js';
import {readFileSync} from 'node:fs';
import {Comet,sampleFrame,scaleFrame,softenColors} from '../dist/canvas.js';
import {toWireFrame,viewportIndex} from '../dist/matrix-coordinates.js';
import {viewportLayout} from '../dist/matrix-layout.js';
import {batteryPercent,displayLevel,displayFrame,frameDelivery,lampBadge,lampName,nativeOutputStatus,outputFaultText,ownerKey,pwmLevel,receiverUid,uidSummaries,visualPreview} from '../dist/display.js';

setLanguage('zh-CN');

test('canvas keeps viewport order and moves each RGB triplet to its calibrated wire slot once', () => {
  const viewport = Uint8Array.from({length:192}, (_, index) => index + 1);
  const copy = viewport.slice();
  const wire = toWireFrame(viewport, viewportLayout);
  assert.deepEqual(viewport, copy);
  assert.equal(new Set(viewportLayout.map(pixel => pixel.rgbIndex)).size, 64);
  assert.equal(new Set(viewportLayout.map(pixel => `${pixel.x},${pixel.y}`)).size, 64);
  for (let row = 0; row < 8; row++) {
    for (let column = 0; column < 8; column++) {
      const at = viewportIndex(column + .5, row + .5);
      const {x, y, rgbIndex} = viewportLayout[at];
      assert.ok(Number.isInteger(x) && x>=1 && x<=8 && Number.isInteger(y) && y>=1 && y<=8);
      assert.deepEqual(wire.slice(3*rgbIndex, 3*rgbIndex+3), viewport.slice(at*3, at*3+3));
    }
  }
});

test('battery shows a fresh percentage and never substitutes voltage',()=>{
  const sample={valid:true,percent:86,estimated:true,observed_at_unix_ms:'10000',max_age_ms:15000,voltage_mv:4163};
  assert.equal(batteryPercent(sample,11000),'86%');
  assert.equal(batteryPercent({...sample,percent:0},11000),'0%');
  assert.equal(batteryPercent({...sample,percent:null},11000),'未知');
  assert.equal(batteryPercent({...sample,valid:false},11000),'未知');
  assert.equal(batteryPercent(sample,25001),'电量待更新');
  assert.equal(batteryPercent({...sample,valid:false,level:'stale'},11000),'电量待更新');
  assert.equal(batteryPercent({valid:false,level:'unknown',observed_at_unix_ms:null,max_age_ms:15000},11000),'未知');
  assert.equal(batteryPercent(sample,9999),'未知');
  setLanguage('en');
  assert.equal(batteryPercent(sample,25001),'Battery reading out of date');
  setLanguage('zh-CN');
});
import {rainbow,luminance,RAINBOW_LUMINANCE} from '../dist/rainbow.js';
import {errorMessage, outputRouteStatus, Producer} from '../dist/producer.js';
import {CONFIRM_MS, LOSS_GRACE_MS, connectionState} from '../dist/connection-state.js';

test('selected lamp route status uses service facts even when legacy signals disagree', () => {
  const access = {mode:'wireless', mode_saved:true, current_control_path:'none', business_ready:false};
  const selected = {connection:{via_device_id:'wrong-host'}, studio_output_route_blocker:'different_network',
    network:{access}};
  assert.deepEqual(outputRouteStatus(selected), {notice:'wirelessDifferentNetwork', receiverId:'wrong-host'});
  access.wireless_receiver = {state:'not_ready', device_id:'bound-host'};
  access.control_block_reason = 'receiver_unavailable';
  assert.deepEqual(outputRouteStatus(selected), {notice:'wirelessReceiverNotReady', receiverId:'bound-host'});
  access.control_block_reason = 'receiver_reconnecting';
  access.wireless_receiver.state = 'reconnecting';
  assert.equal(outputRouteStatus(selected).notice, 'wirelessReceiverReconnecting');
  access.control_block_reason = 'different_network';
  access.wireless_receiver = {state:'unknown', device_id:null};
  assert.equal(outputRouteStatus(selected).notice, 'wirelessDifferentNetwork');
  assert.equal(outputRouteStatus(selected).receiverId, null);
  for (const reason of ['unknown', null, 'future_status']) {
    access.control_block_reason = reason;
    assert.equal(outputRouteStatus(selected).notice, 'controlRouteUnknown');
  }
  access.mode = 'unknown';
  access.last_verified_mode = {mode:'wireless', mode_saved:true, observed_at_unix_ms:'19', boot:'23'};
  assert.equal(outputRouteStatus(selected).notice, 'controlModeUnverified');
});

test('display pipeline keeps missing, lower-bound, zero and output counts distinct', () => {
  assert.deepEqual(frameDelivery({accepted:'10',device_applied:'9'}), {received:'未知',replaced:'未知',output:'未知'});
  assert.deepEqual(frameDelivery({slave_mcu_admitted_lower_bound:'0', physical_output:'0'}), {received:'未知',replaced:'未知',output:'未知'});
  assert.deepEqual(frameDelivery({slave_mcu_admitted_lower_bound:'9',physical_output:'8'}), {received:'≥9',replaced:'未知',output:'8'});
  assert.deepEqual(frameDelivery({slave_mcu_admitted:'11',slave_mcu_admitted_lower_bound:'9',
                              slave_display_replaced:'0',physical_output:'8'}), {received:'11',replaced:'0',output:'8'});
});

test('startup and electrical refresh do not confirm a new user frame', () => {
  for (const mode of ['effect', 'frame']) {
    const pending = {mode, configured_on:true, startup_phase:'waiting_for_first_frame', physical_output_verified:false};
    assert.equal(nativeOutputStatus(pending), '等待首帧');
    assert.equal(nativeOutputStatus({mode}, true), '等待首帧');
    assert.equal(nativeOutputStatus({mode, configured_on:true, last_command:{status:'APPLIED'},
      counters:{physical_output:'60'}}), null);
  }
  const frame = {sequence:'24', record:{native_sequence:'12'}, physical_output_verified:true};
  const led = {mode:'frame', physical_output_verified:true, last_frame:frame,
    last_verified_output:{sequence:'24', native_sequence:'11'}};
  assert.equal(nativeOutputStatus(led), null);
  led.last_verified_output.native_sequence = '12';
  assert.equal(nativeOutputStatus(led), '已确认画面输出');
  led.physical_output_verified = false;
  assert.equal(nativeOutputStatus(led), null);
  const submitted = {mode:'frame', stream_id:'stream-1', startup_phase:'waiting_for_first_frame',
    counters:{driver_submitted:'99', slave_mcu_admitted_lower_bound:'0', physical_output:'0'}};
  assert.equal(nativeOutputStatus(submitted), '驱动已提交画面 · 当前输出待确认');
  submitted.counters.slave_mcu_admitted_lower_bound = '1';
  assert.equal(nativeOutputStatus(submitted), 'LED Module 已接纳画面 · 当前输出待确认');
  assert.equal(nativeOutputStatus({...submitted,...led,physical_output_verified:true}), '已确认画面输出');
});

test('native start exposes pending state before a normal response and clears it on error', async () => {
  const previous=globalThis.fetch, timer=globalThis.setInterval;
  globalThis.setInterval=()=>0;
  const state={schema:'finnox.led.producer/1',service:{connected:true,online:true},ready:true,
    selected:{instance_id:'lamp',fixture:false},features:{effect:true,canvas:true},active:false};
  try {
    for (const mode of ['rejected', 'canvas']) {
      state.driver_settings={effective:{mode:'frame',fps:25,period_us:40_000},revision:'3'};
      const p=new Producer();p.adopt(state);
      let settle;
      globalThis.fetch=(url,body)=>{
        assert.equal(url,'/api/start');
        assert.deepEqual(JSON.parse(body.body),{settings:{brightness:128},instance_id:'lamp',settings_revision:'3'});
        return new Promise(resolve=>{settle=resolve;});
      };
      const starting=p.start({brightness:128});
      assert.equal(p.starting,'canvas');
      assert.equal(p.active,false);
      settle(mode==='rejected' ? {ok:false,json:async()=>({error:{code:'LED_DEVICE_BUSY'}})} :
        {ok:true,json:async()=>({...state, settings:{brightness:128},active:true})});
      if(mode==='rejected')await assert.rejects(starting,/LED_DEVICE_BUSY/);
      else await starting;
      assert.equal(p.starting,null);
      assert.equal(p.active,mode==='canvas');
    }
  } finally {globalThis.fetch=previous;globalThis.setInterval=timer;}
});

test('startup failure shows the two originals and omits the engineering rail readback', async () => {
  const timer=globalThis.setInterval, previous=globalThis.fetch;
  globalThis.setInterval=()=>0;
  const error={message:'启动等待超时',code:'LOCAL_WAIT_TIMEOUT',
    result:{result:{original_operation:{operation:'37'}}},
    release_result:{status:'OUTCOME_UNKNOWN',response:{result:{original_operation:{operation:'38'}}}},
    startup_cleanup:{start_status:'FAILED',power_off_confirmed:true}};
  globalThis.fetch=async()=>({ok:false,json:async()=>({error})});
  try {
    const p=new Producer();
    const text=/启动命令 · 失败（设备原号 37）.*释放控制权 · 结果未知（设备原号 38）/;
    await assert.rejects(p.api('start',{}), err=>text.test(err.message) && err.detail===error);
    p.adopt({service:{connected:true,online:true},error});
    assert.match(errorMessage(p.status.error),text);
    assert.doesNotMatch(errorMessage(p.status.error),/供电|断电/);
  } finally {
    globalThis.setInterval=timer; globalThis.fetch=previous;
  }
});

test('release uses original stop and writer evidence independently of the rail', async () => {
  const timer=globalThis.setInterval,previous=globalThis.fetch;
  globalThis.setInterval=()=>0;
  const state={schema:'finnox.led.producer/1',service:{connected:true,online:true,service_instance:'current'},
    selected:{instance_id:'old_route',uid:'lamp'},writer_id:'writer',features:{},active:true};
  const release={instance_id:'old_route',uid:'lamp',service_instance:'current',
    release:{status:'APPLIED',device_applied:true,response:{result:{original_operation:{operation:'620'}}}},
    readback_error:{code:'LED_ROUTE_CHANGED',result:{result:{original_operation:{operation:'624'}}}}};
  const calls=[];
  globalThis.fetch=async(url,options)=>{
    calls.push([url,JSON.parse(options.body)]);
    return {ok:true,json:async()=>({...state,active:false,writer_id:null,last_release:release})};
  };
  try {
    const producer=new Producer();
    producer.adopt(state);
    await producer.stop();
    assert.deepEqual(calls,[['/api/stop',{instance_id:'old_route',expected_writer_id:'writer'}]]);
    assert.match(producer.shutdown.receipt,/已执行.*620/);
    assert.equal(producer.shutdown.readback,'用户画面停止待确认 · 控制权待确认');
    release.release.response.result.output_stopped=true;
    producer.adopt({...state,selected:{...state.selected,led:{writer:null,native:{status_facts:{powered:true}}}},
      writer_id:null,active:false,last_release:release});
    assert.match(producer.shutdown.receipt,/已执行.*620/);
    assert.equal(producer.shutdown.readback,'用户画面已停止 · 控制权已释放');
    assert.equal(producer.active,false);
  } finally {
    globalThis.setInterval=timer;globalThis.fetch=previous;
  }
});

test('route loss retains NOT_SENT and does not infer stopped from a prior rail read',()=>{
  const timer=globalThis.setInterval;
  globalThis.setInterval=()=>0;
  const loss={status:'NOT_SENT',instance_id:'old_lamp',original_operation:null,current_power_on:null,
    last_observed_power_on:false,power_observed_at_unix_ms:'10000',readback_available:true};
  const state={schema:'finnox.led.producer/1',service:{connected:true,online:true},active:false,features:{},
    route_shutdown:loss,selected:{instance_id:'old_lamp'}};
  try {
    const producer=new Producer();
    producer.adopt(state);
    assert.equal(producer.shutdown.receipt,'关灯未发出');
    assert.equal(producer.shutdown.readback,'用户画面停止待确认 · 控制权待确认');
    assert.equal(producer.active,false);
    producer.adopt({...state,route_shutdown:{...loss,status:'OUTCOME_UNKNOWN',command_id:'cmd-one',
      original_operation:{operation:'620'},writer_readback:{writer_id:null}}});
    assert.match(producer.shutdown.receipt,/结果未知.*620/);
    assert.equal(producer.shutdown.readback,'用户画面停止待确认 · 控制权已释放');
    producer.adopt({...state,route_shutdown:{...loss,status:'APPLIED',original_operation:{operation:'620'},
      output_stopped:true,writer_readback:{writer_id:null}}});
    assert.equal(producer.shutdown.readback,'用户画面已停止 · 控制权已释放');
  } finally {
    globalThis.setInterval=timer;
  }
});

test('output warning uses explicit incident evidence and recovery',()=>{
  assert.equal(outputFaultText({powered:false}),null);
  const observed={id:'3:2:1',boot:'3',observed_at_unix_ms:'2000',kinds:['low_voltage','protection']};
  assert.equal(outputFaultText({...observed,state:'active'}),'输出异常 · 欠压 · 保护已触发');
  assert.equal(outputFaultText({...observed,state:'recovered'}),'输出异常已解除 · 欠压 · 保护已触发');
  assert.equal(outputFaultText({...observed,state:'unknown'}),null);
});

test('Finnox output needs an explicit device and never restarts after route recovery',async()=>{
  const timer=globalThis.setInterval,previous=globalThis.fetch;
  globalThis.setInterval=()=>0;
  const state={schema:'finnox.led.producer/1',service:{connected:true,online:true,service_instance:'service_1'},
    devices:[],selected:null,ready:false,active:false,features:{canvas:true},settings:null};
  const calls=[];
  globalThis.fetch=async(url,options)=>{
    calls.push(url);
    if(url==='/api/start'){state.active=true;state.settings=JSON.parse(options.body).settings;}
    return {ok:true,json:async()=>structuredClone(state)};
  };
  try {
    const p=new Producer();await p.connect();assert.equal(p.ready,false);
    await assert.rejects(()=>p.start({brightness:128}));
    state.selected={id:'simulation-lamp',instance_id:'route_1',fixture:true};
    state.ready=true;state.driver_settings={effective:{mode:'frame', fps:25, period_us:40_000},revision:'1'};
    await p.poll();await p.start({brightness:128});
    assert.equal(p.active,true);assert.equal(p.claimed,false);
    state.ready=state.active=false;await p.poll();assert.equal(p.active,false);
    state.ready=true;await p.poll();assert.equal(p.active,false);assert.equal(p.ready,true);
    assert.equal(p.frame(new Uint8Array(192)),false);
    assert.equal(calls.filter(c=>c==='/api/start').length,1);
    state.driver_settings=null;await p.poll();
    await assert.rejects(()=>p.start({brightness:128}));
  } finally {globalThis.setInterval=timer;globalThis.fetch=previous;}
});

test('64x64 source area-samples to logical top-left 8x8, brightness applied once',()=>{
  const source=new Uint8ClampedArray(64*64*3);
  for(let y=0;y<8;y++)for(let x=0;x<8;x++)source[(y*64+x)*3]=255;
  const frame=sampleFrame(source,128);
  assert.deepEqual([...frame.slice(0,6)],[128,0,0,0,0,0]);assert.equal(frame.slice(3).some(x=>x),false);
});
test('grid decay depends only on exit time, not tail distance or subsequent travel',()=>{
  const comet=new Comet();comet.decay=1;comet.move(4,16);comet.move(60,16);
  const y=(x,row=16)=>luminance([...comet.image().slice((row*64+x)*3,(row*64+x)*3+3)]);
  assert.ok(Math.abs(y(8)-y(32))<1);assert.ok(y(8)>100);
  comet.advance(.5);assert.ok(Math.abs(y(8)-y(32))<1);assert.ok(y(8)>52&&y(8)<55);
  assert.ok(y(60)>100); // Pointer still covers this cell.
  comet.move(60,60);comet.advance(.25);
  assert.ok(y(8)>25&&y(8)<28);assert.ok(y(60)>78&&y(60)<82);
  assert.ok(y(60,60)>100);
});
test('tail contains a whole rainbow that scrolls with time along a fixed snake shape',()=>{
  const comet=new Comet();comet.decay=Infinity;
  comet.move(4,12);comet.move(60,12);comet.move(60,32);comet.move(4,32);comet.move(4,52);comet.move(60,52);comet.leave();
  const color=(image,x,y)=>[...image.slice((y*64+x)*3,(y*64+x)*3+3)];
  const before=comet.image(),colors=[[8,12],[40,12],[50,32],[12,32],[30,52],[58,52]].map(p=>color(before,...p));
  const ratios=colors.map(rgb=>rgb.map(v=>v/Math.max(...rgb)));
  assert.ok(ratios.some(rgb=>rgb[1]>rgb[0]*1.5));
  assert.ok(ratios.some(rgb=>rgb[2]>rgb[1]*1.5));
  assert.ok(ratios.some(rgb=>rgb[0]>rgb[2]*1.5));
  const visits=[...comet.visited];comet.advance(comet.colorPeriod/4);
  const after=comet.image();assert.deepEqual([...comet.visited],visits);
  assert.notDeepEqual(color(before,40,12),color(after,40,12));
  for(let i=0;i<4096;i++)assert.equal(before.slice(i*3,i*3+3).some(v=>v),after.slice(i*3,i*3+3).some(v=>v));
});
test('rainbow palette and all interpolated hues maintain equal linear luminance',()=>{
  for(let step=0;step<720;step++) {
    const rgb=rainbow(step/720);assert.ok(rgb.every(v=>v>=0&&v<=255));
    assert.ok(Math.abs(luminance(rgb)/255-RAINBOW_LUMINANCE)<1e-12);
  }
  const comet=new Comet();comet.decay=Infinity;comet.move(8,32);comet.move(56,32);
  const totals=[];
  for(let step=0;step<60;step++) {
    comet.advance(.01);const image=comet.image();let y=0;
    for(let i=0;i<image.length;i+=3)y+=luminance([...image.slice(i,i+3)]);
    totals.push(y);
  }
  assert.ok((Math.max(...totals)-Math.min(...totals))/Math.min(...totals)<.015);
});
test('small head and a minimum rolling period of 0.3 seconds',()=>{
  const comet=new Comet();assert.equal(comet.radius*2,4);assert.equal(comet.colorPeriod,.6);
  comet.colorPeriod=.3;comet.decay=Infinity;comet.move(40,32);
  const before=comet.image();comet.advance(.075);assert.notDeepEqual(comet.image(),before);
});
test('presentation brightness is fixed while the transmitted 0..255 level scales independently',()=>{
  const comet=new Comet();comet.move(8,32);comet.move(56,32);
  const source=softenColors(sampleFrame(comet.image(),255)),shown=visualPreview(source);
  const levels=[0,1,32,128,255].map(level=>scaleFrame(source,level));
  assert.equal(levels[0].some(v=>v),false);assert.deepEqual(levels.at(-1),source);
  assert.ok(Math.max(...levels[3])<Math.max(...levels[4]));
  for(const output of levels) {
    assert.deepEqual(visualPreview(source),shown);
    assert.ok(shown.some(v=>v>100));assert.equal(output.length,192);
  }
  assert.equal(visualPreview(new Uint8Array(192)).some(v=>v),false);
});
test('occupied grid stays lit; leaving the canvas makes every cell expire exactly',()=>{
  const comet=new Comet();comet.move(8,32);comet.move(56,32);
  comet.advance(2);assert.ok(comet.frame(128).some(x=>x));
  assert.equal(comet.coverage[32*64+8]*comet.fade(32*64+8),0);
  comet.leave();comet.advance(.4);assert.ok(comet.frame(128).some(x=>x));
  comet.advance(.45);assert.equal(comet.image().some(x=>x),false);
  assert.equal(comet.frame(128).some(x=>x),false);
  comet.advance(20);assert.equal(comet.frame(128).some(x=>x),false);
});
test('neighbouring LED colours soften without spreading light or changing the fade intensity',()=>{
  const source=new Uint8Array(192);
  source.set(rainbow(0),26*3);source.set(rainbow(.66),27*3);source.set(rainbow(.34),28*3);
  const result=softenColors(source),distance=(rgb,a,b)=>Math.hypot(...[0,1,2].map(c=>rgb[a*3+c]-rgb[b*3+c]));
  assert.ok(distance(result,26,27)<distance(source,26,27)*.7);
  for(let i=0;i<64;i++) {
    const a=[...source.slice(i*3,i*3+3)],b=[...result.slice(i*3,i*3+3)];
    if(a.some(v=>v))assert.ok(Math.abs(luminance(a)-luminance(b))<.7);
    else assert.equal(b.some(v=>v),false);
  }
});

test('0..255 LED levels are screen-encoded, half brightness remains visible, black stays exact',()=>{
  assert.equal(displayLevel(0),0);assert.equal(displayLevel(255),255);
  assert.equal(displayLevel(128),188);assert.equal(displayLevel(16),71);assert.equal(displayLevel(1),13);
  for(const transfer of ['linear','gamma2'])for(let value=1;value<=255;value++)
    assert.ok(displayLevel(value,transfer)>=displayLevel(value-1,transfer));
  assert.equal(pwmLevel(128,'gamma2'),64);assert.equal(displayLevel(128,'gamma2'),137);
  const raw=new Uint8Array([0,16,128]);assert.deepEqual([...displayFrame(raw)],[0,71,188]);
  assert.deepEqual([...raw],[0,16,128]);
});
function frameSession(overrides = {}) {
  return {schema:'finnox.led.producer/1', snapshot_revision:'1',
    service:{connected:true, online:true, service_instance:'service'},
    selected:{instance_id:'lamp', uid:'112233445566778899AABBCC', fixture:false},
    ready:true, active:false, claimed:false, writer_id:null,
    driver_settings:{instance_id:'lamp', state:'active', revision:'3',
      effective:{mode:'frame', fps:25, period_us:40_000}},
    features:{canvas:true, effect:true, pulse:true}, ...overrides};
}

test('page exit during START releases its late writer and suppresses pending edits', async () => {
  const previousFetch = globalThis.fetch;
  const p = new Producer('page', {previewOnly:true});
  const state = frameSession();
  const active = {...state, snapshot_revision:'2', active:true, claimed:true,
    browser_page:'page', writer_id:'writer'};
  let finishStart;
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push([url, options]);
    if (url === '/api/start') return new Promise(resolve => { finishStart = resolve; });
    return {ok:true, json:async () => ({...state, snapshot_revision:'3'})};
  };
  try {
    p.adopt(state);
    const start = p.start({brightness:31});
    const edit = p.update({brightness:90});
    const exit = p.exit('hidden');
    const close = p.disconnect();
    finishStart({ok:true, json:async () => active});
    await Promise.all([start, edit, exit, close]);
    const [path, stop] = calls[1];
    assert.deepEqual(calls.map(([url]) => url), ['/api/start', '/api/stop']);
    assert.equal(path, '/api/stop');
    assert.deepEqual(JSON.parse(stop.body), {instance_id:'lamp',expected_writer_id:'writer'});
    assert.equal(stop.headers['X-Studio-Page'], 'page');
    assert.equal(stop.headers['X-Studio-Exit'], 'hidden');
    assert.equal(stop.keepalive, true);
    assert.equal(p.writerId, null);
  } finally { globalThis.fetch = previousFetch; }
});

test('closing an already active page sends its STOP without touching another page writer', async () => {
  const previousFetch = globalThis.fetch;
  const p = new Producer('page', {previewOnly:true});
  const state = frameSession({active:true, claimed:true, writer_id:'writer'});
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push([url, options]);
    return {ok:true, json:async () => frameSession({snapshot_revision:'2'})};
  };
  try {
    p.adopt({...state, browser_page:'another-page'});
    await p.exit('pagehide');
    assert.deepEqual(calls, []);
    p.adopt({...state, browser_page:'page'});
    await p.disconnect();
    assert.equal(calls.length, 1);
    const [path, stop] = calls[0];
    assert.equal(path, '/api/stop');
    assert.deepEqual(JSON.parse(stop.body), {instance_id:'lamp',expected_writer_id:'writer'});
    assert.equal(stop.headers['X-Studio-Exit'], 'pagehide');
    assert.equal(stop.keepalive, true);
  } finally { globalThis.fetch = previousFetch; }
});

test('late producer status cannot revive retired driver settings', () => {
  const timer = globalThis.setInterval;
  globalThis.setInterval = () => 0;
  try {
    const p = new Producer();
    const online = {snapshot_revision:'10000000000000001', service:{connected:true,online:true},
      selected:{instance_id:'lamp'}, ready:true, active:true, claimed:true,
      driver_settings:{revision:'5', effective:{mode:'frame',fps:25,period_us:40000}}, features:{canvas:true}};
    p.adopt(online);
    p.adopt({...online, snapshot_revision:'10000000000000002', active:false, claimed:false, driver_settings:null});
    p.adopt(online);
    assert.equal(p.mode, null);
    assert.equal(p.active, false);
    assert.equal(p.frame(new Uint8Array(192)), false);
  } finally {
    globalThis.setInterval = timer;
  }
});

test('runtime start rejections keep their meaning instead of asking to re-apply settings', () => {
  setLanguage('zh-CN');
  try {
    assert.equal(errorText({code:'LED_SETTINGS_RF_PLAN_EXPIRED'}), t('resultRef', t('rfPlanExpired'), 'LED_SETTINGS_RF_PLAN_EXPIRED'));
    assert.equal(t('rfPlanExpired'), '无线预约已超时，未应用新设置。请确认 LED Module 在线后重试。');
    assert.equal(errorText({code:'LED_SETTINGS_PLAN_TIMEOUT'}), t('resultRef', t('rfTimeout'), 'LED_SETTINGS_PLAN_TIMEOUT'));
    assert.equal(errorText({code:'LED_CONNECTION_LOST'}), t('resultRef', t('studio.lampDisconnected'), 'LED_CONNECTION_LOST'));
    assert.equal(t('studio.lampDisconnected'), 'LED Module 连接已中断，画面发送已停止。请确认上一会话已关断后再开始输出。');
    setLanguage('en');
    assert.equal(t('rfPlanExpired'), 'The wireless reservation timed out before the settings took effect. Check that the LED Module is online, then try again.');
    assert.equal(t('studio.lampDisconnected'), 'The LED Module disconnected and this page stopped sending. Confirm the previous output has stopped before starting again.');
    setLanguage('zh-CN');
    for (const code of ['LED_SETTINGS_ROUTE_UNAVAILABLE', 'LED_SETTINGS_RF_NOT_READY'])
      assert.equal(errorText({code}), t('resultRef', t('routePending'), code));
    assert.equal(errorText({code:'LED_SETTINGS_BUSY'}), t('resultRef', t('busyError'), 'LED_SETTINGS_BUSY'));
    assert.equal(errorText({code:'LED_SETTINGS_STALE'}), t('resultRef', t('settingsChanged'), 'LED_SETTINGS_STALE'));
    assert.equal(errorText({code:'LED_SETTINGS_NOT_ACTIVE'}), t('resultRef', t('settingsUnavailable'), 'LED_SETTINGS_NOT_ACTIVE'));
    assert.equal(errorText({code:'LED_SETTINGS_NEW_FUTURE_CODE'}), t('resultRef', t('requestError'), 'LED_SETTINGS_NEW_FUTURE_CODE'));
  } finally { setLanguage('zh-CN'); }
});

test('device badge follows the D4 connection state', () => {
  const selected = {selected:{id:'led'}, ready:false, reattachingUid:null, linkState:'disconnected'};
  assert.equal(lampBadge(selected, {ready:false}), 'net.notConnected');
  assert.equal(lampBadge({...selected, linkState:undefined}, {ready:false}), 'net.notConnected');
  assert.equal(lampBadge({...selected, linkState:'confirming'}, {ready:false}), 'lampUnreachable');
  assert.equal(lampBadge({...selected, linkState:'online'}, {ready:false}), 'lampUnreachable');
  assert.equal(lampBadge({...selected, ready:true, linkState:'confirming'}, {ready:true, fixture:false, hardware_online:true}), 'net.confirming');
  assert.equal(lampBadge({...selected, ready:true, linkState:'online'}, {ready:true, fixture:false, hardware_online:true}), 'lampOnline');
  assert.equal(lampBadge({...selected, ready:true, linkState:'online'}, {ready:true, fixture:true}), 'fixture');
  assert.equal(lampBadge({...selected, reattachingUid:'U'}, {ready:false}), 'reconnectLamp');
  assert.equal(lampBadge({...selected, selected:null}, {ready:false}), 'selectLamp');
  setLanguage('zh-CN');
  assert.equal(t('net.notConnected'), '未连接');
  assert.equal(t('net.confirming'), '正在确认连接稳定性');
  setLanguage('en');
  assert.equal(t('net.notConnected'), 'Not connected');
  assert.equal(t('net.confirming'), 'Checking connection stability');
  setLanguage('zh-CN');
});

test('connection state: no route or unknown is disconnected; a route is confirmed after 3 s', () => {
  const memory = new Map();
  const row = {id:'led', instance_id:'i1', connection:{state:'connected'},
    network:{membership:{state:'joined'}, access:{mode:'wireless', current_control_path:'wireless'}}};
  assert.equal(CONFIRM_MS, 3000);
  assert.equal(connectionState(null, 0, memory), 'disconnected');
  for (const state of ['unknown', 'paired', 'disconnected', 'unreachable', undefined])
    assert.equal(connectionState({...row, connection:{state}}, 0, memory), 'disconnected', String(state));
  assert.equal(connectionState({...row, network:{...row.network, access:{mode:'wireless', current_control_path:'none'}}}, 0, memory), 'disconnected');
  // A wireless member seen only through USB has no business route.
  assert.equal(connectionState({...row, network:{...row.network, access:{mode:'wireless', current_control_path:'usb'}}}, 0, memory), 'disconnected');
  assert.equal(connectionState(row, 10_000, memory), 'confirming');
  assert.equal(connectionState(row, 12_999, memory), 'confirming');
  assert.equal(connectionState(row, 13_000, memory), 'online');
  assert.equal(connectionState({...row, connection:{state:'unknown'}}, 14_000, memory), 'confirming'); // R25 grace
  assert.equal(connectionState(row, 14_500, memory), 'confirming');       // loss resets the 3 s
  assert.equal(connectionState(row, 17_500, memory), 'online');
  assert.equal(connectionState({...row, instance_id:'i2'}, 18_000, memory), 'confirming');  // replug
  const usb = {...row, network:{membership:null, access:{mode:'wired', current_control_path:'usb'}}};
  assert.equal(connectionState(usb, 30_000, memory), 'confirming');       // new route
  assert.equal(connectionState(usb, 33_000, memory), 'online');
  const fixture = {id:'sim', fixture:true, connection:{state:'connected'}};  // no network view
  assert.equal(connectionState(fixture, 0, memory), 'confirming');
  assert.equal(connectionState(fixture, 3_000, memory), 'online');
});

test('connection state turns a 2 s route flap into a steady label', () => {
  // .21 capture (desktop D-07): 45 samples 2 s apart; O = connected wireless route.
  const flaps = 'OOPOOOPPPPPPOOOPPPOOOPPPPPPPPPPOOPPPOOOOOOOOP';
  const on = {id:'led', instance_id:'i1', connection:{state:'connected'}, network:{access:{current_control_path:'wireless'}}};
  const off = {...on, connection:{state:'unknown'}};
  const memory = new Map();
  const labels = [...flaps].map((c, i) => connectionState(c === 'O' ? on : off, i * 2000, memory));
  const changes = values => values.filter((v, i) => i && v !== values[i - 1]).length;
  // r2 D4 alone gave ccdccoddddddccodddccoddddddddddccdddccooooood (未连接 edges 11);
  // the R25 5 s loss grace keeps "未连接" to the two outages longer than 5 s.
  assert.equal(labels.map(v => v[0]).join(''), 'cccccocccdddccocccccocccdddddddcccccccooooooc');
  assert.equal(changes([...flaps]), 11);
  assert.equal(changes(labels), 12);
  assert.equal(changes(labels.map(v => v === 'online')), 8);   // "online" only after 3 s of route
  assert.equal(changes(labels.map(v => v === 'disconnected')), 4);
  assert.equal(labels.filter(v => v === 'online').length, 9);
});

test('connection state R25: a lost route is "checking" for 5 s before "not connected"', () => {
  assert.equal(LOSS_GRACE_MS, 5000);
  const memory = new Map();
  const on = {id:'led', instance_id:'i1', connection:{state:'connected'}, network:{access:{current_control_path:'wireless'}}};
  const off = {...on, connection:{state:'disconnected'}};
  assert.equal(connectionState(off, 0, memory), 'disconnected');      // never seen with a route: at once
  assert.equal(connectionState(off, 9_000, memory), 'disconnected');
  assert.equal(connectionState(on, 10_000, memory), 'confirming');
  assert.equal(connectionState(on, 13_000, memory), 'online');
  assert.equal(connectionState(off, 14_000, memory), 'confirming');   // loss starts the grace
  assert.equal(connectionState(off, 18_999, memory), 'confirming');
  assert.equal(connectionState(off, 19_000, memory), 'disconnected'); // 5 s after the loss
  assert.equal(connectionState(off, 20_000, memory), 'disconnected');
  assert.equal(connectionState(on, 21_000, memory), 'confirming');
  assert.equal(connectionState(off, 22_000, memory), 'confirming');   // lost inside the 3 s: new grace
  assert.equal(connectionState(on, 25_000, memory), 'confirming');
  assert.equal(connectionState(on, 28_000, memory), 'online');
  assert.equal(connectionState(off, 30_000, memory), 'confirming');
  assert.equal(connectionState(off, 29_000, memory), 'disconnected'); // clock went backwards: no grace
});

test('connection state discards history on rollback at first loss and during confirmation', () => {
  const memory = new Map();
  const on = {id:'led', instance_id:'i1', connection:{state:'connected'}};
  const off = {...on, connection:{state:'unknown'}};
  const observations = [
    [on, 10_000, 'confirming'],
    [on, 13_000, 'online'],
    [off, 12_000, 'disconnected'],
    [off, 14_000, 'disconnected'],
    [on, 15_000, 'confirming'],
    [on, 17_999, 'confirming'],
    [on, 18_000, 'online'],
    [off, 19_000, 'confirming'],
    [off, 21_000, 'confirming'],
    [off, 20_000, 'disconnected'],
    [off, 22_000, 'disconnected'],
    [on, 23_000, 'confirming'],
    [on, 26_000, 'online'],
    [on, 25_000, 'confirming'],
    [on, 27_999, 'confirming'],
    [on, 28_000, 'online'],
  ];
  for (const [row, time, expected] of observations)
    assert.equal(connectionState(row, time, memory), expected, String(time));
});

test('producer uses monotonic time and keeps controls independent of the label', context => {
  let clock = 10_000;
  let wall = 1_000_000;
  context.mock.method(performance, 'now', () => clock);
  context.mock.method(Date, 'now', () => wall);

  const producer = new Producer('page', {previewOnly:true});
  const lamp = {id:'led', uid:'lamp-stable-id', instance_id:'i1', fixture:false,
    connection:{state:'connected'}, network:{access:{mode:'wired', current_control_path:'usb'}}};
  const offline = {...lamp, connection:{state:'unknown'}};
  const state = {schema:'finnox.led.producer/1', service:{connected:true, online:true},
    ready:true, selected:lamp, features:{canvas:true}, active:false, driver_settings:{
      instance_id:'i1', state:'active', revision:'3', effective:{mode:'frame', fps:25, period_us:40_000}}};
  let revision = 0;
  const snapshot = (at, selected = lamp, ready = true) => {
    clock = at;
    producer.adopt({...state, selected, ready, snapshot_revision:String(++revision)});
  };

  snapshot(10_000);
  assert.equal(producer.linkState, 'confirming');
  assert.equal(producer.ready, true);
  wall -= 60_000;
  snapshot(13_000);
  assert.equal(producer.linkState, 'online');
  snapshot(14_000, offline, false);
  assert.equal(producer.linkState, 'confirming');
  assert.equal(producer.ready, false);
  assert.equal(producer.supports('canvas'), true);
  assert.equal(producer.frame(new Uint8Array(192)), false);

  wall += 120_000;
  snapshot(16_000);
  assert.equal(producer.linkState, 'confirming');
  assert.equal(producer.ready, true);
  assert.equal(producer.active, false);
  snapshot(18_999);
  assert.equal(producer.linkState, 'confirming');
  snapshot(19_000);
  assert.equal(producer.linkState, 'online');

  snapshot(20_000, offline, false);
  wall -= 120_000;
  snapshot(24_999, offline, false);
  assert.equal(producer.linkState, 'confirming');
  snapshot(25_000, offline, false);
  assert.equal(producer.linkState, 'disconnected');
  assert.equal(producer.supports('canvas'), true);

  snapshot(26_000);
  snapshot(29_000);
  assert.equal(producer.linkState, 'online');
  snapshot(30_000, null, false);
  assert.equal(producer.linkState, 'disconnected');
  snapshot(31_000, offline, false);
  assert.equal(producer.linkState, 'disconnected');
});

test('static and dynamic UI strings are complete in both languages', () => {
  const files = ['index.html', 'app.js', 'display.js', 'producer.js'];
  const keys = new Set();
  for (const file of files) {
    const contents = readFileSync(new URL('../dist/' + file, import.meta.url), 'utf8');
    for (const [,key] of contents.matchAll(/(?:data-i18n(?:-aria)?="|\bt\(')([\w.]+)['"]/g)) keys.add(key);
  }
  // Keys chosen by lampBadge() and ownerKey() are passed to t() indirectly.
  for (const key of ['reconnectLamp', 'selectLamp', 'net.notConnected', 'lampUnreachable', 'net.confirming',
    'fixture', 'lampOnline', 'statusPending', 'thisStudio', 'otherStudio', 'available', 'awaitingSettings']) keys.add(key);
  try {
    for (const locale of ['en', 'zh-CN']) {
      setLanguage(locale);
      for (const key of keys) {
        assert.equal(hasText(key), true, key);
        assert.ok(t(key, 12, 20));
      }
      assert.doesNotMatch(errorText({code:'LED_DEVICE_BUSY',message:'[hidden detail]'}), /hidden detail/);
      assert.match(errorText({code:'LED_DEVICE_BUSY'}), /LED_DEVICE_BUSY/);
      assert.equal(frameDelivery({physical_output:'0'}).output, locale==='en' ? 'Unknown' : '未知');
    }
  } finally {
    setLanguage('zh-CN');
  }
});

test('control row shows a dash while the selected lamp is unreachable (LS-11)', () => {
  const lamp = {selected:{id:'led'}, ready:false, otherOwner:false, claimed:false, pageOwnsWriter:true};
  assert.equal(ownerKey(lamp, false), null);
  assert.equal(ownerKey(lamp, true), null);
  assert.equal(ownerKey({...lamp, otherOwner:true}, false), 'otherStudio');
  assert.equal(ownerKey({...lamp, ready:true}, false), 'awaitingSettings');
  assert.equal(ownerKey({...lamp, ready:true}, true), 'available');
  assert.equal(ownerKey({...lamp, ready:true, claimed:true}, true), 'thisStudio');
  assert.equal(ownerKey({...lamp, selected:null}, false), 'awaitingSettings');
});

test('SDK 0.3 connection and lease end codes have their own guidance', () => {
  setLanguage('zh-CN');
  for (const code of ['CONNECTION_LOST', 'SERVICE_OFFLINE'])
    assert.equal(errorText({code}), t('resultRef', t('retryDiscovery'), code));
  assert.equal(errorText({code:'INSTANCE_CHANGED'}), t('resultRef', t('writerError'), 'INSTANCE_CHANGED'));
  for (const code of ['LEASE_EXPIRED', 'RENEW_FAILED']) {
    assert.equal(errorText({code}), t('resultRef', t('renewalEnded'), code));
    assert.equal(errorText({code, cause_code:'STALE_WRITER'}), t('resultRef', t('writerRetired'), code));
    assert.equal(errorText({code, cause_code:'RESULT_TOO_LARGE'}), t('resultRef', t('renewalResultTooLarge'), code));
  }
  assert.equal(errorText({code:'STALE_WRITER'}), t('resultRef', t('writerRetired'), 'STALE_WRITER'));
  assert.equal(errorText({code:'RESULT_TOO_LARGE'}), t('resultRef', t('resultTooLarge'), 'RESULT_TOO_LARGE'));
  assert.equal(errorText({code:'LED_STOP_UNCONFIRMED'}), t('resultRef', t('stopReceiptPending'), 'LED_STOP_UNCONFIRMED'));
  assert.equal(errorText({code:'RENEW_CONFIRMATION_TIMEOUT'}), t('resultRef', t('renewalUnconfirmed'), 'RENEW_CONFIRMATION_TIMEOUT'));
});


test('older template projections do not expose Start or revive a writer', async () => {
  const producer = new Producer(undefined, {previewOnly:true});
  const state = frameSession();
  for (const path of ['usb', 'wireless']) {
    const instance = {...state.selected, network:{access:{current_control_path:path}}};
    producer.adopt({...state, selected:instance, active:true, writer_id:'original',
      driver_settings:{...state.driver_settings, effective:{mode:'effect', fps:5, period_us:200000}}});
    assert.equal(producer.frameSettingsRequired, true);
    assert.equal(producer.mode, null);
    assert.equal(producer.active, false);
    assert.equal(producer.exitOwner.expected_writer_id, 'original');
    await assert.rejects(producer.start({brightness:128}), /LED_SETTINGS_NOT_ACTIVE/);
  }
});


test('UID summaries group case variants and extend only distinct collisions', () => {
  const usb = 'A0B1C2D3AB00112233E339E3';
  const rf = 'A0B1C2D3AB00112233E339E4';
  const peer = 'A0B1C2D3CA00112233E339E3';
  const other = 'FEDCBA987654321001E339E3';
  const summarize = uidSummaries([usb, rf, peer, other, other.toLowerCase(), 'E339E3']);
  assert.equal(summarize(usb), usb);
  assert.equal(summarize(rf), rf);
  assert.equal(summarize(peer), 'A0B1C2D3CA');
  assert.equal(summarize(other.toLowerCase()), 'FEDCBA98');
  assert.equal(summarize('E339E3'), undefined);
});

test('generated names work without a valid UID and explicit aliases are preserved', () => {
  assert.equal(lampName({name:'LED Module E339E3'}), 'LED Module');
  assert.equal(lampName({name:'LED Module E339E3',local_alias:'Desk'}), 'Desk');
});

test('receiver UID needs a bound identity or a full receiver id', () => {
  const host = '654321fe7856341201e339e3';
  const id = 'receiver_' + host.toUpperCase();
  const parent = {network:{membership:{host_device_id:id, host_uid:host}}};
  assert.equal(receiverUid(parent,id), host);
  assert.equal(receiverUid({},id), host.toUpperCase());
  assert.equal(receiverUid(parent,'receiver_E339E3'), null);
  parent.network.membership.host_uid = '341278564523671201E339E3';
  assert.equal(receiverUid(parent,id), null);
});

test('retired HTTP frame cannot block or unlock a later stream, other lamp stays independent', async () => {
  const inflight = [];
  function page(name) {
    const p = new Producer(name, {previewOnly:true});
    p.api = (_path, body) => new Promise(resolve => inflight.push({resolve, body}));
    const attach = (instance, stream) => {
      const state = frameSession({active:true, claimed:true, browser_page:name, writer_id:name + stream,
        led:{writer:{writer_id:name + stream}, stream_id:stream}});
      state.selected.instance_id = instance;
      state.selected.led = state.led;
      state.driver_settings.instance_id = instance;
      p.adopt(state);
    };
    return {p, attach};
  }
  const a = page('a'), b = page('b'), rgb = new Uint8Array(192);
  a.attach('a1', 'old'); b.attach('b1', 'other');
  assert.equal(a.p.frame(rgb),true);
  assert.equal(b.p.frame(rgb),true);
  a.attach('a2', 'new'); rgb[0]=40;
  assert.equal(a.p.frame(rgb),true);
  assert.deepEqual(inflight.map(call=>[call.body.instance_id,call.body.stream_id,call.body.rgb[0]]),
    [['a1','old',0],['b1','other',0],['a2','new',40]]);
  inflight[0].resolve({}); await new Promise(resolve=>setImmediate(resolve));
  assert.equal(a.p.frame(rgb),false);
  assert.equal(b.p.frame(rgb),false);
  inflight[2].resolve({}); await new Promise(resolve=>setImmediate(resolve));
  assert.equal(a.p.frame(rgb),true);
  assert.equal(b.p.frame(rgb),false);
});
