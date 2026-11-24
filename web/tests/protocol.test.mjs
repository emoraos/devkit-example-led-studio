// File version: 0.3.36
// SPDX-License-Identifier: MIT
import test from 'node:test';
import assert from 'node:assert/strict';
import {setLanguage, t, hasText, errorText} from '../dist/i18n.js';
import {readFileSync} from 'node:fs';
import {Comet,effectFrame,sampleFrame,scaleFrame,softenColors} from '../dist/canvas.js';
import {batteryPercent,displayLevel,displayFrame,frameDelivery,nativeOutputStatus,outputFaultText,pwmLevel,visualPreview} from '../dist/display.js';

setLanguage('zh-CN');

test('battery shows a fresh percentage and never substitutes voltage',()=>{
  const sample={valid:true,percent:86,estimated:true,observed_at_unix_ms:'10000',max_age_ms:15000,voltage_mv:4163};
  assert.equal(batteryPercent(sample,11000),'86%');
  assert.equal(batteryPercent({...sample,percent:0},11000),'0%');
  assert.equal(batteryPercent({...sample,percent:null},11000),'未知');
  assert.equal(batteryPercent({...sample,valid:false},11000),'未知');
  assert.equal(batteryPercent(sample,25001),'未知');
  assert.equal(batteryPercent(sample,9999),'未知');
});
import {rainbow,luminance,RAINBOW_LUMINANCE} from '../dist/rainbow.js';
import {errorMessage, firstTemplateReceipt, Producer} from '../dist/producer.js';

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
  assert.equal(nativeOutputStatus(submitted), '灯板已接纳画面 · 当前输出待确认');
  assert.equal(nativeOutputStatus({...submitted,...led,physical_output_verified:true}), '已确认画面输出');
});

test('native start exposes pending state before a normal response and clears it on error', async () => {
  const previous=globalThis.fetch, timer=globalThis.setInterval;
  globalThis.setInterval=()=>0;
  const state={schema:'finnox.led.producer/1',service:{connected:true,online:true},ready:true,
    selected:{instance_id:'lamp',fixture:false},features:{effect:true,canvas:true},active:false};
  try {
    for (const mode of ['effect', 'canvas']) {
      state.driver_settings={effective:{mode:mode==='canvas'?'frame':'effect',period_us:40000},revision:'3'};
      const p=new Producer();p.adopt(state);
      let settle;
      globalThis.fetch=(url,body)=>{
        assert.equal(url,'/api/start');
        assert.deepEqual(JSON.parse(body.body),{settings:{brightness:128},instance_id:'lamp',settings_revision:'3'});
        return new Promise(resolve=>{settle=resolve;});
      };
      const starting=p.start({brightness:128});
      assert.equal(p.starting,mode);
      assert.equal(p.active,false);
      settle(mode==='effect' ? {ok:false,json:async()=>({error:{code:'LED_DEVICE_BUSY'}})} :
        {ok:true,json:async()=>({...state, settings:{brightness:128},active:true})});
      if(mode==='effect')await assert.rejects(starting,/LED_DEVICE_BUSY/);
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
    devices:[],selected:null,ready:false,active:false,features:{effect:true,canvas:false},settings:null};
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
    state.ready=true;state.driver_settings={effective:{mode:'effect'},revision:'1'};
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
test('local effect preview has a continuous breathing cycle and explicit off',()=>{
  const s={effect:'breath',period_ms:2000,brightness:128,color:[255,0,0],color2:[0,0,255],direction:1,form:8,palette:'custom'};
  assert.equal(effectFrame(s,0).some(x=>x),false);assert.equal(effectFrame(s,1)[0],128);
  assert.equal(effectFrame({...s,effect:'off'},1).some(x=>x),false);
});

test('template chase follows the physical columns from the bottom-left corner', () => {
  const settings = {effect:'chase', period_ms:1000, brightness:255,
    color:[255,0,0], color2:[255,0,0], direction:1, form:1, palette:'custom'};
  const lit = (step, direction=1) => Array.from(effectFrame({...settings,direction}, step/64).entries())
    .filter(([,level]) => level > 0)
    .map(([channel]) => [(channel/3)%8, Math.floor(channel/24)]);
  assert.deepEqual([0,1,7,8,56,63,64].map(step => lit(step)), [
    [[0,7]], [[0,6]], [[0,0]], [[1,7]], [[7,7]], [[7,0]], [[0,7]],
  ]);
  assert.deepEqual([0,1,8,9,63].map(step => lit(step,-1)), [
    [[0,7]], [[7,0]], [[7,7]], [[6,0]], [[0,6]],
  ]);
});

function templateSession(overrides = {}) {
  return {schema:'finnox.led.producer/1', snapshot_revision:'1',
    service:{connected:true, online:true, service_instance:'service'},
    selected:{instance_id:'lamp', uid:'112233445566778899AABBCC', fixture:false},
    ready:true, active:false, claimed:false, writer_id:null,
    driver_settings:{instance_id:'lamp', state:'active', revision:'3',
      effective:{mode:'effect', period_us:1000}},
    features:{canvas:true, effect:true, pulse:true}, ...overrides};
}

test('START uses the latest input and live edits keep the initial template receipt', async () => {
  const previousFetch = globalThis.fetch;
  const p = new Producer('page', {previewOnly:true});
  const state = templateSession();
  const session = {...state, snapshot_revision:'2', active:true, claimed:true,
    browser_page:'page', writer_id:'writer'};
  const first = {instance_id:'lamp', settings_revision:'3', requested_artwork:{brightness:31},
    receipt:{status:'APPLIED',device_applied:true,fixture:false,request_id:'start-request',
      original_operation:{operation:'24'}}};
  let respond;
  const calls = [];
  globalThis.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    calls.push([url, body]);
    if (url === '/api/start') return new Promise(resolve => { respond = resolve; });
    return {ok:true, json:async () => ({...session, snapshot_revision:String(calls.length+1),
      settings:body.settings, first_template:first, last_command:{request_id:'another-request'}})};
  };
  try {
    p.adopt(state);
    await p.update({brightness:14});
    assert.deepEqual(calls, []);
    const start = p.start({brightness:31});
    const obsolete = p.update({brightness:72});
    const latest = p.update({brightness:90});
    respond({ok:true, json:async () => ({...session, settings:first.requested_artwork, first_template:first})});
    await Promise.all([start, obsolete, latest]);
    await p.update({brightness:90});
    await p.update({brightness:125});
    assert.deepEqual(calls, [
      ['/api/start',{settings:{brightness:31},instance_id:'lamp',settings_revision:'3'}],
      ['/api/update',{settings:{brightness:90},instance_id:'lamp',settings_revision:'3',expected_writer_id:'writer'}],
      ['/api/update',{settings:{brightness:125},instance_id:'lamp',settings_revision:'3',expected_writer_id:'writer'}],
    ]);
    assert.deepEqual(p.firstTemplate, first);
    assert.match(firstTemplateReceipt(first), /已执行.*24/);
    assert.match(firstTemplateReceipt({receipt:{status:'APPLIED',command_id:'via-host'}}), /未确认.*via-host/);
    assert.equal(firstTemplateReceipt({receipt:{status:'APPLIED',fixture:true}}), t('simulatedOutput'));
  } finally { globalThis.fetch = previousFetch; }
});

test('template layout survives STOP and generation changes until a confirmed mode replaces it', async () => {
  const previousFetch = globalThis.fetch;
  const p = new Producer('page', {previewOnly:true});
  const state = templateSession({active:true, claimed:true, writer_id:'writer'});
  const successor = templateSession({snapshot_revision:'5', service:{...state.service,service_instance:'new'},
    selected:{...state.selected,uid:state.selected.uid.toLowerCase(),instance_id:'replacement'}});
  const frameSettings = {...state.driver_settings, revision:'4', effective:{mode:'frame'}};
  let respond;
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push([url, JSON.parse(options.body)]);
    return new Promise(resolve => { respond = resolve; });
  };
  try {
    p.adopt(state);
    const stopping = p.stop();
    p.adopt({...state, snapshot_revision:'2', selected:null, ready:false, driver_settings:null});
    assert.equal(p.mode, null);
    assert.equal(p.displayMode, 'effect');
    assert.equal(p.frame(new Uint8Array(192)), false);
    respond({ok:true, json:async () => templateSession({snapshot_revision:'3', driver_settings:null})});
    await stopping;
    assert.equal(p.displayMode, 'effect');
    await assert.rejects(p.start({brightness:25}), {code:'LED_SETTINGS_NOT_ACTIVE'});
    p.adopt({...successor, driver_settings:frameSettings});
    assert.equal(p.mode, null);
    assert.equal(p.displayMode, 'effect');
    await assert.rejects(p.start({brightness:25}), {code:'LED_SETTINGS_NOT_ACTIVE'});
    p.adopt({...successor, snapshot_revision:'6',
      driver_settings:{...frameSettings, instance_id:'replacement', state:'draft'}});
    assert.equal(p.mode, null);
    assert.equal(p.displayMode, 'effect');
    p.adopt({...successor, snapshot_revision:'7', driver_settings:{...frameSettings, instance_id:'replacement'}});
    assert.equal(p.mode, 'canvas');
    assert.equal(p.displayMode, 'canvas');
    p.adopt({...successor, snapshot_revision:'8', selected:{instance_id:'other',uid:'2233445566778899AABBCCDD'},
      driver_settings:null});
    assert.equal(p.displayMode, null);
    assert.deepEqual(calls, [['/api/stop',{instance_id:'lamp',expected_writer_id:'writer'}]]);
  } finally { globalThis.fetch = previousFetch; }
});

test('page exit during START releases its late writer and suppresses pending edits', async () => {
  const previousFetch = globalThis.fetch;
  const p = new Producer('page', {previewOnly:true});
  const state = templateSession();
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
  const state = templateSession({active:true, claimed:true, writer_id:'writer'});
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push([url, options]);
    return {ok:true, json:async () => templateSession({snapshot_revision:'2'})};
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
      driver_settings:{revision:'5', effective:{mode:'frame',period_us:40000}}, features:{canvas:true}};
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

test('static and dynamic UI strings are complete in both languages', () => {
  const files = ['index.html', 'app.js', 'display.js', 'producer.js'];
  const keys = new Set();
  for (const file of files) {
    const contents = readFileSync(new URL('../dist/' + file, import.meta.url), 'utf8');
    for (const [,key] of contents.matchAll(/(?:data-i18n(?:-aria)?="|\bt\(')(\w+)['"]/g)) keys.add(key);
  }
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
