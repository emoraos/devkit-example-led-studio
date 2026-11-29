// File version: 0.3.39
// SPDX-License-Identifier: MIT
// The one place that turns a Runtime device row into the lamp connection label
// (DESIGN-r2 D4): 'disconnected' | 'confirming' | 'online'. Only the label waits.
// Controls keep following the real route (producer.ready), never 'confirming'.
// r2.1 R25 (owner decision 2026-11-24): after a route this page saw is lost the
// label is 'confirming' for LOSS_GRACE_MS, and only then 'disconnected', so a
// short dropout never shows "未连接". A lamp never seen with a route here is
// 'disconnected' at once. Same rule as the desktop's connection-state.ts.

export const CONFIRM_MS = 3000;
export const LOSS_GRACE_MS = 5000;
const defaultMemory = new Map();

// Current route of a device row, or null. Only connection.state 'connected'
// counts (unknown, paired, disconnected and a missing state do not). A row
// without a network view (fixture or older Runtime) is routed by that
// connection itself. A wireless member whose current path is not wireless has
// lost its business route even while USB is attached.
export function currentRoute(row) {
  if (!row || row.connection?.state !== 'connected') return null;
  const network = row.network, access = network?.access;
  if (!access) return 'device';
  const path = access.current_control_path;
  if (path !== 'usb' && path !== 'wireless') return null;
  if (network.membership?.state === 'joined' && access.mode === 'wireless' && path !== 'wireless') return null;
  return path;
}

// observedAtMs is the time this row was observed (milliseconds, one clock).
// The first observation of a route, or of a new route or device instance,
// starts CONFIRM_MS of 'confirming'. The first observation without a route
// after a seen route starts LOSS_GRACE_MS of 'confirming'. A timestamp older
// than the last snapshot invalidates that device's route and loss history.
export function connectionState(row, observedAtMs, memory = defaultMemory) {
  const key = String(row?.id ?? row?.uid ?? '');
  const route = currentRoute(row);
  let seen = memory.get(key);
  if (seen && observedAtMs < seen.lastObservedAt) seen = undefined;
  if (!route) {
    const lostSince = seen?.lostSince ?? observedAtMs;
    if (seen && observedAtMs - lostSince < LOSS_GRACE_MS) {
      memory.set(key, {lostSince, lastObservedAt: observedAtMs});
      return 'confirming';
    }
    memory.delete(key);
    return 'disconnected';
  }
  const identity = `${row.instance_id ?? ''}|${route}`;
  const since = seen?.identity === identity ? seen.since : observedAtMs;
  memory.set(key, {identity, since, lastObservedAt: observedAtMs});
  return observedAtMs - since >= CONFIRM_MS ? 'online' : 'confirming';
}
