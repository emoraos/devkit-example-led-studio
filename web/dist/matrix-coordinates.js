// File version: 0.3.66
// SPDX-License-Identifier: MIT

const matrixSize = 8;

export function pointerPosition(canvas, event, size) {
  const {left, top, width, height} = canvas.getBoundingClientRect();
  const scale = (position, start, extent) => Math.max(0, Math.min(size - 0.001, (position - start) * size / extent));
  return [scale(event.clientX, left, width), scale(event.clientY, top, height)];
}

export function viewportIndex(column, row) {
  return Math.floor(row) * matrixSize + Math.floor(column);
}

export function toWireFrame(viewportFrame, layout) {
  const wire = new Uint8Array(viewportFrame.length);
  for (const [pixel, {rgbIndex}] of layout.entries()) {
    const from = pixel * 3, to = rgbIndex * 3;
    wire[to] = viewportFrame[from];
    wire[to + 1] = viewportFrame[from + 1];
    wire[to + 2] = viewportFrame[from + 2];
  }
  return wire;
}
