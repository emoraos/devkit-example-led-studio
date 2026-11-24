// File version: 0.3.35
// SPDX-License-Identifier: MIT
import {rainbow,luminance} from './rainbow.js';
const clamp = (v, min, max) => Math.max(min, Math.min(max, v));
const wrap = v => (v % 1 + 1) % 1;
export class Comet {
  constructor() {
    this.radius=2; this.decay=.85; this.wavelength=128; this.colorPeriod=.6;
    this.time=0; this.travel=0; this.position=null;
    this.visited=new Float64Array(4096).fill(-Infinity);
    this.coverage=new Float32Array(4096); this.pathDistance=new Float32Array(4096);
  }
  clear() {
    this.visited.fill(-Infinity);this.coverage.fill(0);this.pathDistance.fill(0);
    this.position=null;this.travel=0;
  }
  leave() { this.position=null; }
  move(x,y) {
    x=clamp(x,0,63); y=clamp(y,0,63);
    const previous=this.position, [px,py]=previous||[x,y];
    const distance=Math.hypot(x-px,y-py);
    const count=Math.max(1,Math.ceil(distance/.5)),start=this.travel;
    for(let s=1;s<=count;s++)this.stamp(px+(x-px)*s/count,py+(y-py)*s/count,start+distance*s/count);
    this.travel+=distance;this.position=[x,y];
  }
  fade(at) {
    if(!Number.isFinite(this.visited[at]))return 0;
    return clamp(1-(this.time-this.visited[at])/Math.max(.05,this.decay),0,1);
  }
  stamp(x,y,distance) {
    const r=this.radius;
    for(let yy=Math.max(0,Math.floor(y-r-1));yy<=Math.min(63,Math.ceil(y+r+1));yy++)
      for(let xx=Math.max(0,Math.floor(x-r-1));xx<=Math.min(63,Math.ceil(x+r+1));xx++) {
        const weight=clamp(r+.5-Math.hypot(xx-x,yy-y),0,1);if(!weight)continue;
        const at=yy*64+xx;
        this.coverage[at]=Math.max(this.coverage[at]*this.fade(at),weight);
        this.visited[at]=this.time;this.pathDistance[at]=distance;
      }
  }
  advance(dt) {
    this.time+=Math.max(0,dt);
    // Cells under the pointer are still occupied. Their timers start on exit.
    if(this.position)this.stamp(...this.position,this.travel);
  }
  image() {
    const result=new Uint8ClampedArray(64*64*3);
    for(let at=0;at<4096;at++) {
      if(!this.coverage[at])continue;
      const level=this.coverage[at]*this.fade(at);
      if(!level){this.coverage[at]=0;continue;}
      const phase=this.time/Math.max(.3,this.colorPeriod)-this.pathDistance[at]/this.wavelength;
      const color=rainbow(phase);
      for(let c=0;c<3;c++)result[at*3+c]=Math.round(color[c]*level);
    }
    return result;
  }
  frame(brightness) { return scaleFrame(softenColors(sampleFrame(this.image(),255)),brightness); }
}
export function sampleFrame(source,brightness) {
  const sums=new Float32Array(192),out=new Uint8Array(192);
  for(let y=0;y<64;y++)for(let x=0;x<64;x++)for(let c=0;c<3;c++)
    sums[(Math.floor(y/8)*8+Math.floor(x/8))*3+c]+=source[(y*64+x)*3+c];
  for(let i=0;i<192;i++)out[i]=Math.round(sums[i]/64*brightness/255);
  return out;
}
export function scaleFrame(source,brightness) {
  return Uint8Array.from(source,value=>Math.round(value*brightness/255));
}
export function softenColors(source,width=8,height=8) {
  // Smooth chroma, not brightness: no light spreads into black neighbours,
  // and no temporal filter prolongs the age-based fade.
  const result=new Uint8Array(source.length),ys=new Float64Array(width*height);
  for(let i=0;i<ys.length;i++)ys[i]=luminance([...source.slice(i*3,i*3+3)]);
  for(let y=0;y<height;y++)for(let x=0;x<width;x++) {
    const at=y*width+x;if(!ys[at])continue;
    const color=[0,0,0];let weightY=0;
    for(let dy=-1;dy<=1;dy++)for(let dx=-1;dx<=1;dx++) {
      const xx=x+dx,yy=y+dy;if(xx<0||xx>=width||yy<0||yy>=height)continue;
      const neighbour=yy*width+xx,weight=(dx===0?2:1)*(dy===0?2:1);
      weightY+=ys[neighbour]*weight;
      for(let c=0;c<3;c++)color[c]+=source[neighbour*3+c]*weight;
    }
    for(let c=0;c<3;c++)result[at*3+c]=Math.round(clamp(color[c]*ys[at]/weightY,0,255));
  }
  return result;
}
export function effectFrame(settings, elapsed) {
  const out=new Uint8Array(192), phase=wrap(elapsed/(settings.period_ms/1000)), effect=settings.effect;
  if(effect==='off')return out;
  const light=effect==='breath'?(1-Math.cos(phase*Math.PI*2))/2:1;
  for(let y=0;y<8;y++)for(let x=0;x<8;x++) {
    // The first LED is at the lower left. Chain order goes up each column.
    const physical=x*8+(7-y);
    const spatial=wrap(phase*settings.direction+physical*settings.form/64);
    let value=settings.color, scalar=light;
    if(['chase','gradient','wave'].includes(effect)) {
      if(settings.palette==='rgb') {
        const at=spatial*3, index=Math.floor(at), f=at-index;
        value=[0,1,2].map(c=>255*((c===index?1-f:0)+(c===(index+1)%3?f:0)));
      } else { const f=1-Math.abs(spatial*2-1); value=settings.color.map((v,c)=>v*(1-f)+settings.color2[c]*f); }
    }
    if(effect==='chase')scalar=(physical-Math.floor(wrap(phase*settings.direction)*64)+64)%64<settings.form?1:0;
    if(effect==='wave')scalar=(1-Math.cos(spatial*Math.PI*2))/2;
    value.forEach((v,c)=>{out[(y*8+x)*3+c]=Math.round(v*settings.brightness/255*scalar);});
  }
  return out;
}
