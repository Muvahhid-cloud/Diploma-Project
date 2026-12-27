// Open shutters beside a window. Their width is not stored: it follows from the free wall next to
// the window, by the same rule as `building/hosting.py shutter_width` in the API.
import type { Door, Window } from "../model/types";

const WIDTH = { min: 0.25, max: 0.6 }; // half the window, within these limits
const GAP = 0.03; // left free beside a shutter
const LEAST = 0.18; // narrower than this there is no room for shutters

/** Width of each shutter beside `win`; null without shutters or without room for them. */
export function shutterWidth(
  win: Window,
  hosted: readonly (Door | Window)[],
  wallLength: number,
): number | null {
  if (!win.properties.shutter_color) return null;
  const a = win.position.x;
  const b = a + win.dimensions.width;
  let room = Math.min(a, wallLength - b);
  for (const other of hosted) {
    if (other.id === win.id) continue;
    const lo = other.position.x;
    const gap = lo >= b ? lo - b : a - (lo + other.dimensions.width);
    const shared = other.type === "window" && Boolean(other.properties.shutter_color);
    room = Math.min(room, shared ? gap / 2 : gap);
  }
  const wanted = Math.min(Math.max(win.dimensions.width / 2, WIDTH.min), WIDTH.max);
  const width = Math.min(wanted, room - GAP);
  return width >= LEAST ? Math.round(width * 1000) / 1000 : null;
}
