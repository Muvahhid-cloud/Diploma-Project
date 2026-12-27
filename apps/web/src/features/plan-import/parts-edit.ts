// The parts of the house (main house, garage, wings) seen from above, to add, remove, move and
// resize by hand (docs/plan-import.md §6.20). Pure, in metres: x along the street from the left,
// y away from the street. The server checks and builds the result like any other reading.
import { type EditableReading, type Volume, volumesOf } from "./marks-edit";

export interface Rect {
  x_m: number;
  y_m: number;
  width_m: number;
  depth_m: number;
}
export type Part = Volume & Rect;
export type PartKind = "garage" | "wing" | "upper";

/** The most parts a house can have (Shell.volumes). */
export const MAX_PARTS = 8;
/** The smallest and largest side of a part a person can set (m). */
export const SIDE = { min: 1, max: 40 };
/** An edge this close to another part's edge joins it (m). */
const SNAP = 0.4;
/** Parts are joined where they share at least this much wall (m), or floor (m²). */
const JOIN = 1;

const cm = (v: number) => Math.round(v * 100) / 100;
const rectOf = (v: Rect): Rect => ({
  x_m: v.x_m,
  y_m: v.y_m,
  width_m: v.width_m,
  depth_m: v.depth_m,
});

export function isPlaced(reading: EditableReading): boolean {
  return reading.marks?.placed === true;
}

/** The parts as they stand: where the user put them, else as the house was built. */
export function partsOf(reading: EditableReading, built: ReadonlyMap<string, Rect>): Part[] {
  const placed = isPlaced(reading);
  return volumesOf(reading).map((v) => ({ ...v, ...((!placed && built.get(v.key)) || {}) }));
}

function withParts(reading: EditableReading, parts: Part[]): EditableReading {
  const { building } = reading.sheet;
  const marks = reading.marks ?? { views: [], angled: [] };
  return {
    ...reading,
    marks: { ...marks, placed: true },
    sheet: {
      ...reading.sheet,
      building: { ...building, shell: { ...building.shell, volumes: parts } },
    },
  };
}

/** Back to the sizes measured on the photo; parts the user added keep the place they were given. */
export function measureAgain(reading: EditableReading, read: EditableReading): EditableReading {
  if (!reading.marks) return reading;
  const first = new Map(volumesOf(read).map((v) => [v.key, rectOf(v)]));
  const parts = volumesOf(reading).map((v) => ({ ...v, ...first.get(v.key) }));
  const next = withParts(reading, parts);
  return { ...next, marks: { ...reading.marks, placed: false } };
}

const right = (r: Rect) => r.x_m + r.width_m;
const back = (r: Rect) => r.y_m + r.depth_m;
const top = (p: Part) => p.base_storey + p.storeys;
const sameStorey = (a: Part, b: Part) => a.base_storey < top(b) && b.base_storey < top(a);
/** A one-storey garage may reach under the house, which goes on above it (layout/shell.py). */
const underHouse = (a: Part, b: Part) =>
  a.garage !== b.garage && (a.garage ? a : b).storeys === 1 && (a.garage ? a : b).base_storey === 0;
const clash = (a: Part, b: Part) => sameStorey(a, b) && !underHouse(a, b);
const overlapX = (a: Rect, b: Rect) => Math.min(right(a), right(b)) - Math.max(a.x_m, b.x_m);
const overlapY = (a: Rect, b: Rect) => Math.min(back(a), back(b)) - Math.max(a.y_m, b.y_m);
const overlaps = (a: Rect, b: Rect) => overlapX(a, b) > 0.01 && overlapY(a, b) > 0.01;

function nearest(value: number, edges: number[]): number {
  const best = edges.reduce<number | null>(
    (b, e) =>
      Math.abs(e - value) <= SNAP && (b === null || Math.abs(e - value) < Math.abs(b - value))
        ? e
        : b,
    null,
  );
  return best ?? value;
}

/** Out of the parts it runs into on its own storeys, the shortest way. */
function pushedOut(part: Part, others: Part[]): Part {
  let p = part;
  for (let round = 0; round < others.length; round++) {
    const hit = others.find((o) => clash(p, o) && overlaps(p, o));
    if (!hit) return p;
    const ways: Rect[] = [
      { ...rectOf(p), x_m: hit.x_m - p.width_m },
      { ...rectOf(p), x_m: right(hit) },
      { ...rectOf(p), y_m: hit.y_m - p.depth_m },
      { ...rectOf(p), y_m: back(hit) },
    ];
    const far = (w: Rect) => Math.abs(w.x_m - p.x_m) + Math.abs(w.y_m - p.y_m);
    p = { ...p, ...ways.reduce((a, b) => (far(b) < far(a) ? b : a)) };
  }
  return p;
}

const inField = (v: number) => Math.min(40, Math.max(-40, v));

function replace(parts: Part[], key: string, change: (p: Part, others: Part[]) => Part): Part[] {
  const others = parts.filter((p) => p.key !== key);
  return parts.map((p) => (p.key === key ? change(p, others) : p));
}

/**
 * A part moved by (dx, dy); its edges join edges close by and it never stands in another, but a
 * garage may go under the house.
 */
export function movePart(
  reading: EditableReading,
  built: ReadonlyMap<string, Rect>,
  key: string,
  dx: number,
  dy: number,
  { snap = true }: { snap?: boolean } = {},
): EditableReading {
  const parts = replace(partsOf(reading, built), key, (p, others) => {
    let [x, y] = [p.x_m + dx, p.y_m + dy];
    if (snap) {
      const xs = others.flatMap((o) => [o.x_m, right(o)]);
      const ys = others.flatMap((o) => [o.y_m, back(o)]);
      const pick = (at: number, size: number, edges: number[]) => {
        const [low, high] = [nearest(at, edges), nearest(at + size, edges) - size];
        const [dl, dh] = [Math.abs(low - at), Math.abs(high - at)];
        return dh > 1e-6 && (dl < 1e-6 || dh < dl) ? high : low;
      };
      [x, y] = [pick(x, p.width_m, xs), pick(y, p.depth_m, ys)];
    }
    const moved = pushedOut({ ...p, x_m: x, y_m: y }, others);
    return { ...moved, x_m: cm(inField(moved.x_m)), y_m: cm(inField(moved.y_m)) };
  });
  return withParts(reading, parts);
}

export type Corner = "front left" | "front right" | "back left" | "back right";

/** A corner of a part moved to (x, y); the opposite corner stays where it is. */
export function resizePart(
  reading: EditableReading,
  built: ReadonlyMap<string, Rect>,
  key: string,
  corner: Corner,
  x: number,
  y: number,
  { snap = true }: { snap?: boolean } = {},
): EditableReading {
  let refused = false;
  const parts = replace(partsOf(reading, built), key, (p, others) => {
    const cx = snap
      ? nearest(
          x,
          others.flatMap((o) => [o.x_m, right(o)]),
        )
      : x;
    const cy = snap
      ? nearest(
          y,
          others.flatMap((o) => [o.y_m, back(o)]),
        )
      : y;
    const [x0, x1] = corner.endsWith("left") ? [cx, right(p)] : [p.x_m, cx];
    const [y0, y1] = corner.startsWith("front") ? [cy, back(p)] : [p.y_m, cy];
    const next = { ...p, x_m: cm(x0), y_m: cm(y0), width_m: cm(x1 - x0), depth_m: cm(y1 - y0) };
    const fits = [next.width_m, next.depth_m].every((s) => s >= SIDE.min && s <= SIDE.max);
    refused =
      !fits ||
      others.some((o) => clash(next, o) && overlaps(next, o) && !overlaps(p, o)) ||
      Math.abs(next.x_m) > 40 ||
      Math.abs(next.y_m) > 40;
    return next;
  });
  return refused ? reading : withParts(reading, parts);
}

/** Another width or depth, typed in. Parts that stand against the moved side move along. */
export function sizePart(
  reading: EditableReading,
  built: ReadonlyMap<string, Rect>,
  key: string,
  size: { width_m?: number; depth_m?: number },
): EditableReading {
  const parts = partsOf(reading, built);
  const old = parts.find((p) => p.key === key);
  if (!old) return reading;
  const limit = (v: number) => cm(Math.min(SIDE.max, Math.max(SIDE.min, v)));
  const next = {
    ...old,
    width_m: limit(size.width_m ?? old.width_m),
    depth_m: limit(size.depth_m ?? old.depth_m),
  };
  const [dw, dd] = [next.width_m - old.width_m, next.depth_m - old.depth_m];
  if (dw === 0 && dd === 0) return reading;
  const beyond = (edge: number, limitEdge: number) => edge >= limitEdge - 0.05;
  return withParts(
    reading,
    parts.map((p) => {
      if (p.key === key) return next;
      return {
        ...p,
        x_m: cm(inField(beyond(p.x_m, right(old)) ? p.x_m + dw : p.x_m)),
        y_m: cm(inField(beyond(p.y_m, back(old)) ? p.y_m + dd : p.y_m)),
      };
    }),
  );
}

const DEFAULTS: Record<PartKind, { width_m: number; depth_m: number }> = {
  garage: { width_m: 4, depth_m: 6.5 },
  wing: { width_m: 4, depth_m: 5 },
  // Long enough for a stair up to it.
  upper: { width_m: 7, depth_m: 5 },
};

function freeKey(parts: Part[], kind: PartKind): string {
  const taken = new Set(parts.map((p) => p.key));
  let n = 1;
  let key: string = kind;
  while (taken.has(key)) key = `${kind}_${++n}`;
  return key;
}

function mainOf(parts: Part[]): Part | undefined {
  const size = (p: Part) => p.width_m * p.depth_m * p.storeys;
  return parts
    .filter((p) => !p.garage && p.base_storey === 0)
    .reduce<Part | undefined>((a, b) => (!a || size(b) > size(a) ? b : a), undefined);
}

/** Where a new part of this kind goes; null when there is no room for one. */
function placeFor(parts: Part[], kind: PartKind): (Rect & { base_storey: number }) | null {
  const main = mainOf(parts);
  if (!main) return null;
  const size = DEFAULTS[kind];
  if (kind === "upper") {
    // Over a low part first (a room over the garage), else on the main house.
    const free = (p: Part) =>
      top(p) < 3 && !parts.some((o) => o !== p && top(o) > top(p) && overlaps(o, p));
    // The first room upstairs needs a stair, so it goes over the main house, not a garage.
    const upstairs = parts.some((p) => top(p) > 1);
    const under = parts
      .filter((p) => free(p) && (upstairs || p === main))
      .sort((a, b) => top(a) - top(b) || Number(a === main) - Number(b === main))[0];
    if (!under) return null;
    return {
      x_m: under.x_m,
      y_m: under.y_m,
      width_m: under === main ? cm(Math.min(size.width_m, main.width_m)) : under.width_m,
      depth_m: under === main ? cm(Math.min(size.depth_m, main.depth_m)) : under.depth_m,
      base_storey: top(under),
    };
  }
  const depth = cm(Math.min(size.depth_m, main.depth_m));
  const width = cm(Math.min(size.width_m, main.width_m));
  const places: Rect[] = [
    { x_m: right(main), y_m: main.y_m, width_m: size.width_m, depth_m: depth },
    { x_m: main.x_m - size.width_m, y_m: main.y_m, width_m: size.width_m, depth_m: depth },
    { x_m: main.x_m, y_m: back(main), width_m: width, depth_m: size.depth_m },
    { x_m: main.x_m, y_m: main.y_m - size.depth_m, width_m: width, depth_m: size.depth_m },
  ];
  const ground = parts.filter((p) => p.base_storey === 0);
  const free = places.find((r) => !ground.some((g) => overlaps(g, r)));
  return free ? { ...rounded(free), base_storey: 0 } : null;
}

const rounded = (r: Rect): Rect => ({
  x_m: cm(r.x_m),
  y_m: cm(r.y_m),
  width_m: cm(r.width_m),
  depth_m: cm(r.depth_m),
});

export function canAdd(
  reading: EditableReading,
  built: ReadonlyMap<string, Rect>,
  kind: PartKind,
): boolean {
  const parts = partsOf(reading, built);
  return parts.length < MAX_PARTS && placeFor(parts, kind) !== null;
}

/** A new part beside (or on) the house, in the main house's materials. Returns its key. */
export function addPart(
  reading: EditableReading,
  built: ReadonlyMap<string, Rect>,
  kind: PartKind,
): { reading: EditableReading; key: string } | null {
  const parts = partsOf(reading, built);
  const main = mainOf(parts);
  const place = placeFor(parts, kind);
  if (!main || !place || parts.length >= MAX_PARTS) return null;
  const key = freeKey(parts, kind);
  const part: Part = {
    ...place,
    key,
    storeys: 1,
    garage: kind === "garage",
    roof: { ...main.roof, ridge: null, high_side: null, eaves_m: null },
  };
  const next = withParts(reading, [...parts, part]);
  const { building } = next.sheet;
  const faces = building.shell.faces ?? [];
  const skins = faces.filter((f) => f.volume === main.key).map((f) => ({ ...f, volume: key }));
  return {
    key,
    reading: {
      ...next,
      sheet: {
        ...next.sheet,
        building: {
          ...building,
          shell: { ...building.shell, faces: [...faces, ...skins].slice(0, 16) },
        },
      },
    },
  };
}

/** The house needs one part with rooms on the ground. */
export function canRemove(reading: EditableReading, key: string): boolean {
  return volumesOf(reading).some((v) => v.key !== key && !v.garage && v.base_storey === 0);
}

/** The house without a part and without everything read or marked on it. */
export function removePart(
  reading: EditableReading,
  built: ReadonlyMap<string, Rect>,
  key: string,
): EditableReading {
  if (!canRemove(reading, key)) return reading;
  const parts = partsOf(reading, built);
  const at = parts.findIndex((p) => p.key === key);
  if (at < 0) return reading;
  const next = withParts(
    reading,
    parts.filter((p) => p.key !== key),
  );
  const { building } = next.sheet;
  const { shell } = building;
  const others = <T extends { volume?: string | null }>(list: T[] | undefined) =>
    (list ?? []).filter((item) => item.volume !== key);
  const marks = next.marks ?? { views: [], angled: [] };
  return {
    ...next,
    marks: {
      ...marks,
      views: marks.views
        .map((v) => ({
          ...v,
          boxes: others(v.boxes),
          gables: others(v.gables),
          openings: v.openings.map((o) => (o.volume === key ? { ...o, volume: null } : o)),
        }))
        .filter((v) => v.boxes.length > 0),
      angled: marks.angled
        .map((a) => ({ ...a, walls: others(a.walls) }))
        .filter((a) => a.walls.length > 0),
    },
    sheet: {
      ...next.sheet,
      building: {
        ...building,
        // "/volumes/2/roof": how each part was known, by its number.
        shell_evidence: (building.shell_evidence ?? []).flatMap((e) => {
          const found = /^\/volumes\/(\d+)(.*)$/.exec(e.part);
          if (!found) return [e];
          const n = Number(found[1]);
          if (n === at) return [];
          return [n > at ? { ...e, part: `/volumes/${n - 1}${found[2]}` } : e];
        }),
        shell: {
          ...shell,
          bands: others(shell.bands),
          faces: others(shell.faces),
          gables: others(shell.gables),
          chimneys: others(shell.chimneys),
          openings: others(shell.openings),
          entrance: shell.entrance === key ? null : shell.entrance,
        },
      },
    },
  };
}

export interface PartProblem {
  key: string;
  why: "loose" | "floating" | "inside" | "garage_up";
}

/** Why the parts cannot be built as they stand, in words the builder would use later. */
export function partProblems(parts: Part[]): PartProblem[] {
  const out: PartProblem[] = [];
  parts.forEach((p, i) => {
    if (p.garage && p.base_storey > 0) out.push({ key: p.key, why: "garage_up" });
    if (
      parts.some((o, j) => j < i && clash(p, o) && overlapX(p, o) > 0.35 && overlapY(p, o) > 0.35)
    )
      out.push({ key: p.key, why: "inside" });
    if (p.base_storey > 0) {
      const rest = parts
        .filter((o) => top(o) === p.base_storey && overlaps(o, p))
        .reduce((sum, o) => sum + overlapX(o, p) * overlapY(o, p), 0);
      if (rest < JOIN) out.push({ key: p.key, why: "floating" });
    }
  });
  // On every storey all parts are one building.
  const loose = new Set<string>();
  const joined = (a: Part, b: Part) =>
    Math.max(overlapX(a, b), overlapY(a, b)) >= JOIN &&
    Math.min(overlapX(a, b), overlapY(a, b)) >= -0.05;
  for (let s = 0; s < 3; s++) {
    const here = parts.filter((p) => p.base_storey <= s && s < top(p));
    const start = mainOf(here) ?? here[0];
    if (!start) continue;
    const reached = new Set([start]);
    for (const p of reached) for (const o of here) if (joined(p, o)) reached.add(o);
    here.filter((p) => !reached.has(p)).forEach((p) => loose.add(p.key));
  }
  return [...out, ...[...loose].map((key) => ({ key, why: "loose" as const }))];
}
