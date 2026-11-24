// File version: 0.3.32
// SPDX-License-Identifier: MIT
// Six-colour rolling rainbow. All anchors share the same linear-light luminance.
export const LUMA=[.2126,.7152,.0722];
export const RAINBOW_LUMINANCE=.42;
export const luminance=rgb=>rgb.reduce((sum,value,c)=>sum+value*LUMA[c],0);
const anchors=[[1,0,0],[1,.3,0],[1,1,0],[0,1,0],[0,.08,1],[.55,0,1]];
const palette=anchors.map(rgb=>{
  const y=luminance(rgb);
  if(y>=RAINBOW_LUMINANCE)return rgb.map(v=>v*RAINBOW_LUMINANCE/y);
  // Pure blue cannot reach the target in gamut; lift it toward white.
  const lift=(RAINBOW_LUMINANCE-y)/(1-y);
  return rgb.map(v=>v+(1-v)*lift);
});
export function rainbow(phase) {
  const at=((phase%1+1)%1)*palette.length,index=Math.floor(at),t=at-index;
  const f=t*t*(3-2*t);
  // Linear-light interpolation preserves the anchors' equal luminance.
  return palette[index].map((value,c)=>255*(value*(1-f)+palette[(index+1)%palette.length][c]*f));
}
