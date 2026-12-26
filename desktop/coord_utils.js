'use strict';

function clamp(val, min, max) {
  if (!Number.isFinite(val)) return min;
  if (val < min) return min;
  if (val > max) return max;
  return val;
}

/**
 * Convert a physical screen coordinate ({ x, y }) to overlay-window-local DIP
 * coordinates relative to `display.bounds`, clamped inside the display.
 *
 * @param {{ x: number, y: number }} physPt
 * @param {{ bounds: { x: number, y: number, width: number, height: number } }} display
 * @param {(pt: { x: number, y: number }) => { x: number, y: number }} screenToDipFn
 * @returns {{ x: number, y: number }}
 */
function physicalToOverlayDip(physPt, display, screenToDipFn) {
  const bounds = (display && display.bounds) || { x: 0, y: 0, width: 1920, height: 1080 };
  const maxX = Math.max(0, Number(bounds.width || 0) - 1);
  const maxY = Math.max(0, Number(bounds.height || 0) - 1);

  const px = physPt && Number.isFinite(Number(physPt.x)) ? Math.round(Number(physPt.x)) : 0;
  const py = physPt && Number.isFinite(Number(physPt.y)) ? Math.round(Number(physPt.y)) : 0;

  const dip = typeof screenToDipFn === 'function'
    ? screenToDipFn({ x: px, y: py })
    : { x: px, y: py };

  const relX = Number(dip.x) - Number(bounds.x || 0);
  const relY = Number(dip.y) - Number(bounds.y || 0);

  return {
    x: clamp(Math.round(relX), 0, maxX),
    y: clamp(Math.round(relY), 0, maxY),
  };
}

/**
 * Convert a physical bounding rectangle ({ left, top, right, bottom }) to
 * overlay-window-local DIP box coordinates ({ left, top, width, height, right, bottom }).
 *
 * @param {{ left: number, top: number, right: number, bottom: number }} rect
 * @param {{ bounds: { x: number, y: number, width: number, height: number } }} display
 * @param {(pt: { x: number, y: number }) => { x: number, y: number }} screenToDipFn
 * @returns {{ left: number, top: number, width: number, height: number, right: number, bottom: number } | null}
 */
function rectToOverlayDip(rect, display, screenToDipFn) {
  if (!rect || typeof rect !== 'object') return null;
  const tl = physicalToOverlayDip(
    { x: rect.left ?? 0, y: rect.top ?? 0 },
    display,
    screenToDipFn
  );
  const br = physicalToOverlayDip(
    { x: rect.right ?? rect.left ?? 0, y: rect.bottom ?? rect.top ?? 0 },
    display,
    screenToDipFn
  );
  const left = Math.min(tl.x, br.x);
  const top = Math.min(tl.y, br.y);
  const right = Math.max(tl.x, br.x);
  const bottom = Math.max(tl.y, br.y);
  return {
    left,
    top,
    right,
    bottom,
    width: Math.max(0, right - left),
    height: Math.max(0, bottom - top),
  };
}

module.exports = {
  physicalToOverlayDip,
  rectToOverlayDip,
};
