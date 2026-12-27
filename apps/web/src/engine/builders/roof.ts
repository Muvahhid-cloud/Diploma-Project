import { Matrix4, Vector2, Vector3 } from "three";

import type { BoxFaces, MeshBuilder } from "../geometry/mesh-builder";
import { coloredMaterialKey } from "../materials/material-cache";
import { bbox, ensureCCW, type P2 } from "../math/polygon";
import { elementMatrix } from "../math/transform";
import type { ModelIndex } from "../model/model-index";
import type { Roof, Wall, Window } from "../model/types";
import { contentKey, part } from "./common";
import {
  assertDimensions,
  type BuildContext,
  InvalidElementError,
  type RenderDescriptor,
} from "./types";

const PARAPET_T = 0.2;
const COPING_T = 0.04;
const COPING_OVERHANG = 0.03;
/** Library material of roof trim: fascia and verge bands, soffits, parapet coping (V3). */
export const ROOF_TRIM = "roof_trim";

/** Faces the roof derives from the walls that support it (V3): parapets and gable ends. */
interface Enclosure {
  /** Facade (right/exterior face) finish key of the supporting exterior walls. */
  outer: string;
  /** Interior (left face) finish key. */
  inner: string;
  thickness: number;
}

interface PlanRect {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

/** A supporting wall that rises above the eaves: its plan extent and top, in roof coordinates. */
interface HighWall {
  rect: PlanRect;
  top: number;
}

/** The exterior walls a roof bears on (`supports` relationships), lowest id first. */
function roofBearers(roof: Roof, index: ModelIndex): Wall[] {
  const walls: Wall[] = [];
  for (const el of index.elementsById.values()) {
    if (el.type !== "wall" || el.properties.wall_kind !== "exterior") continue;
    if (el.relationships.some((r) => r.kind === "supports" && r.target_id === roof.id))
      walls.push(el);
  }
  return walls.sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
}

/**
 * Low eaves (1.7.0): the walls of a gable end that rise above the eaves wall. The derived gable
 * infill starts at their tops, so it never covers their windows.
 */
function highWalls(roof: Roof, walls: Wall[], index: ModelIndex): HighWall[] {
  if (roof.properties.roof_type !== "gable" || walls.length === 0) return [];
  const toRoof = elementMatrix(roof, index).invert();
  const out = walls.map((w) => {
    const m = toRoof.clone().multiply(elementMatrix(w, index));
    const a = new Vector3(0, 0, w.dimensions.height).applyMatrix4(m);
    const c = new Vector3(w.dimensions.length, 0, w.dimensions.height).applyMatrix4(m);
    const r = (v: number) => Math.round(v * 1e4) / 1e4;
    return {
      rect: {
        x0: r(Math.min(a.x, c.x)),
        y0: r(Math.min(a.y, c.y)),
        x1: r(Math.max(a.x, c.x)),
        y1: r(Math.max(a.y, c.y)),
      },
      top: r(a.z),
    };
  });
  const eaves = Math.min(...out.map((w) => w.top));
  return out.filter((w) => w.top > eaves + 0.01);
}

/**
 * The exterior walls a roof bears on (`supports` relationships), lowest id first. Parapets and
 * gable-end infill take their finishes, so they read as the wall continuing up to the roof.
 */
export function roofEnclosure(roof: Roof, index: ModelIndex): Enclosure | null {
  const w = roofBearers(roof, index)[0];
  if (!w) return null;
  const core = w.material_id ?? "__missing__";
  return {
    outer: coloredMaterialKey(
      w.properties.finish_right_id ?? core,
      w.properties.finish_right_color,
    ),
    inner: coloredMaterialKey(w.properties.finish_left_id ?? core, w.properties.finish_left_color),
    thickness: w.dimensions.thickness,
  };
}

/**
 * A requested gable cladding (1.5.0, `gable_material_id`) replaces the outer finish of the
 * derived end walls; a roof on posts (no supporting wall) then gets thin clad gable ends too.
 */
export function gableCladding(roof: Roof, enclosure: Enclosure | null): Enclosure | null {
  const gable = roof.properties.gable_material_id;
  if (!gable) return enclosure;
  if (!enclosure) return { outer: gable, inner: gable, thickness: GABLE_BOARDS };
  return { ...enclosure, outer: gable };
}

/** Thickness of the clad gable ends of a roof on posts (porch, covered balcony). */
const GABLE_BOARDS = 0.06;

/**
 * Roofs (docs/3d-engine.md §8, §23). z = 0 is the top of the covering at the eaves; the
 * covering is `thickness` thick, measured vertically. Pitched roofs require a rectangular
 * outline (v1). Trim (fascia, verge, soffit, coping) uses the library's `roof_trim`; parapets
 * and gable-end infill take the finishes of the supporting walls.
 */
export function buildRoof(roof: Roof, ctx: BuildContext): RenderDescriptor[] {
  assertDimensions(roof);
  const material = roof.material_id ?? "__missing__";
  const enclosure = gableCladding(roof, roofEnclosure(roof, ctx.index));
  const bearers = roofBearers(roof, ctx.index);
  const high = highWalls(roof, bearers, ctx.index);
  const cheeks = roof.properties.cheeks ? roofEnclosure(roof, ctx.index) : null;
  const key = contentKey(
    "roof",
    roof.dimensions,
    roof.properties,
    material,
    enclosure,
    ...(high.length ? [high] : []),
    ...(cheeks ? [cheeks] : []),
    ...(ctx.index.gableWindows.get(roof.id) ?? []).map((w) => [
      w.properties.gable_end,
      w.position,
      w.dimensions,
    ]),
  );
  const outline = ensureCCW(roof.properties.outline.map((p) => [p.x, p.y] as P2));
  return part(ctx, roof, "body", key, elementMatrix(roof, ctx.index), (mb) => {
    const t = roof.dimensions.thickness;
    if (roof.properties.roof_type === "flat") {
      const fascia = roof.properties.fascia_material_id ?? ROOF_TRIM;
      flatRoof(mb, outline, t, roof.properties.parapet_height, material, enclosure, fascia);
      return;
    }
    if (outline.length !== 4)
      throw new InvalidElementError(roof, "pitched roofs need a rectangular outline");
    const b = bbox(outline);
    const slope = Math.tan((roof.properties.pitch_deg * Math.PI) / 180);
    if (roof.properties.cheeks && cheeks)
      dormerCheeks(mb, b, t, slope, roof.dimensions.overhang, roof.properties.cheeks, cheeks);
    if (roof.properties.roof_type === "shed") {
      const frame = shedFrame(roof.properties.high_side ?? "N", b);
      const pitch = (roof.properties.pitch_deg * Math.PI) / 180;
      const alongX = roof.properties.high_side !== "E" && roof.properties.high_side !== "W";
      const L = alongX ? b.maxX - b.minX : b.maxY - b.minY;
      const D = alongX ? b.maxY - b.minY : b.maxX - b.minX;
      shedRoof(mb, L, D, Math.tan(pitch), t, material, frame);
      if (enclosure)
        shedEnds(mb, L, D, t, Math.tan(pitch), roof.dimensions.overhang, enclosure, frame);
      return;
    }
    const alongX = roof.properties.ridge_axis === "x";
    // Build with the ridge along local x, then rotate into place for ridge_axis "y".
    const L = alongX ? b.maxX - b.minX : b.maxY - b.minY;
    const D = alongX ? b.maxY - b.minY : b.maxX - b.minX;
    const frame = alongX
      ? new Matrix4().makeTranslation(b.minX, b.minY, 0)
      : new Matrix4()
          .makeTranslation(b.maxX, b.minY, 0)
          .multiply(new Matrix4().makeRotationZ(Math.PI / 2));
    const pitch = (roof.properties.pitch_deg * Math.PI) / 180;
    const h = (D / 2) * Math.tan(pitch);
    const hip = roof.properties.roof_type === "hip";
    // A hip with a gable end against a wall (1.6.0): local x = 0 is the west end (ridge along
    // x) or the south end (ridge along y).
    const end = roof.properties.gable_end ?? null;
    const cut: Cut = !hip || end === null ? null : end === "W" || end === "S" ? "start" : "end";
    const local = ({ x0, y0, x1, y1 }: PlanRect): PlanRect =>
      alongX
        ? { x0: x0 - b.minX, y0: y0 - b.minY, x1: x1 - b.minX, y1: y1 - b.minY }
        : { x0: y0 - b.minY, y0: b.maxX - x1, x1: y1 - b.minY, y1: b.maxX - x0 };
    const notches = (roof.properties.notches ?? []).map(local);
    pitchedRoof(mb, L, D, h, t, hip, material, frame, cut, notches);
    if (!hip && enclosure) {
      const tops = high.map(({ rect, top }) => ({ rect: local(rect), top }));
      const over = roof.dimensions.overhang;
      const holes = gableHoles(roof, D, ctx.index);
      gableEnds(mb, L, D, h, t, Math.tan(pitch), over, enclosure, frame, tops, holes);
    }
  });
}

function flatRoof(
  mb: MeshBuilder,
  outline: P2[],
  t: number,
  parapet: number,
  material: string,
  enclosure: Enclosure | null,
  fascia: string = ROOF_TRIM,
) {
  const pts = outline.map(([x, y]) => new Vector2(x, y));
  // The edge band (fascia) in its own material (schema 1.5.0), the soffit in the roof trim.
  mb.prism(pts, [], -t, 0, { top: material, bottom: ROOF_TRIM, side: fascia });
  if (parapet <= 0) return;
  // The parapet is the facade carried up past the roof: facade finish outside and inside
  // (rendered upstand), capped by a trim coping that overhangs both faces a little.
  const outer = enclosure?.outer ?? material;
  const inner = enclosure?.outer ?? material;
  const faces: BoxFaces = { px: outer, nx: outer, py: inner, ny: outer, pz: ROOF_TRIM, nz: outer };
  for (let i = 0; i < outline.length; i++) {
    const [x0, y0] = outline[i];
    const [x1, y1] = outline[(i + 1) % outline.length];
    const len = Math.hypot(x1 - x0, y1 - y0);
    // Inward normal of a CCW edge is (-dy, dx): the parapet sits inside the outline.
    const nx = -(y1 - y0) / len;
    const ny = (x1 - x0) / len;
    const m = new Matrix4()
      .makeTranslation(
        (x0 + x1) / 2 + (nx * PARAPET_T) / 2,
        (y0 + y1) / 2 + (ny * PARAPET_T) / 2,
        0,
      )
      .multiply(new Matrix4().makeRotationZ(Math.atan2(y1 - y0, x1 - x0)));
    mb.box([len, PARAPET_T, parapet - COPING_T], [0, 0, (parapet - COPING_T) / 2], faces, m);
    mb.box(
      [len + 2 * COPING_OVERHANG, PARAPET_T + 2 * COPING_OVERHANG, COPING_T],
      [0, 0, parapet - COPING_T / 2],
      ROOF_TRIM,
      m,
    );
  }
}

/**
 * Gable or hip roof over an L x D rectangle with the ridge along x at height h.
 * Top surface (covering) + an underside (soffit, trim) offset down by t + fascia/verge bands.
 */
type Cut = "start" | "end" | null;

function pitchedRoof(
  mb: MeshBuilder,
  L: number,
  D: number,
  h: number,
  t: number,
  hip: boolean,
  material: string,
  frame: Matrix4,
  cut: Cut = null,
  notches: PlanRect[] = [],
) {
  const inset = hip ? Math.min(D / 2, cut === null ? L / 2 : L) : 0;
  const r0 = new Vector3(cut === "start" ? 0 : inset, D / 2, h);
  const r1 = new Vector3(cut === "end" ? L : L - inset, D / 2, h);
  const c = [
    new Vector3(0, 0, 0),
    new Vector3(L, 0, 0),
    new Vector3(L, D, 0),
    new Vector3(0, D, 0),
  ];
  // Top faces (outward = up-ish), as [polygon, outward hint].
  const faces: [Vector3[], Vector3][] = [
    [[c[0], c[1], r1, r0], new Vector3(0, -1, 1)],
    [[c[2], c[3], r0, r1], new Vector3(0, 1, 1)],
  ];
  if (hip && cut !== "end") faces.push([[c[1], c[2], r1], new Vector3(1, 0, 1)]);
  if (hip && cut !== "start") faces.push([[c[3], c[0], r0], new Vector3(-1, 0, 1)]);
  const down = (v: Vector3) => new Vector3(v.x, v.y, v.z - t);
  const at = (v: Vector3) => v.clone().applyMatrix4(frame);
  const dir = (v: Vector3) => v.clone().transformDirection(frame);
  for (const [poly, out] of faces) {
    for (const piece of openPolygon(poly, notches)) {
      mb.face(piece.map(at), material, dir(out));
      mb.face(piece.map(down).map(at), ROOF_TRIM, dir(out.clone().negate()));
    }
    // The cut edges of a notch, as thick as the roof.
    for (const n of notches) {
      const p = clip(
        clip(clip(clip(poly, "x", n.x0, 1), "x", n.x1, -1), "y", n.y0, 1),
        "y",
        n.y1,
        -1,
      );
      for (let i = 0; i < p.length; i++) {
        const a = p[i];
        const b = p[(i + 1) % p.length];
        const mid = a.clone().add(b).multiplyScalar(0.5);
        const side = NOTCH_SIDES.find(
          ([axis, edge]) =>
            Math.abs(a[axis] - b[axis]) < 1e-6 && Math.abs(mid[axis] - n[edge]) < 1e-6,
        );
        if (side && !onRim(mid, L, D))
          mb.face([a, b, down(b), down(a)].map(at), ROOF_TRIM, dir(side[2]));
      }
    }
  }
  // A gable end against a wall is closed by a trim triangle (hidden by the wall it meets).
  if (cut === "end") mb.face([c[1], c[2], r1].map(at), ROOF_TRIM, dir(new Vector3(1, 0, 0)));
  if (cut === "start") mb.face([c[3], c[0], r0].map(at), ROOF_TRIM, dir(new Vector3(-1, 0, 0)));
  // Fascia (eaves) and verge bands along the free boundary of the top surface.
  const bands: [Vector3, Vector3, Vector3][] = hip
    ? [
        [c[0], c[1], new Vector3(0, -1, 0)],
        ...(cut === "end"
          ? ([
              [c[1], r1, new Vector3(1, 0, 0)],
              [r1, c[2], new Vector3(1, 0, 0)],
            ] as [Vector3, Vector3, Vector3][])
          : ([[c[1], c[2], new Vector3(1, 0, 0)]] as [Vector3, Vector3, Vector3][])),
        [c[2], c[3], new Vector3(0, 1, 0)],
        ...(cut === "start"
          ? ([
              [c[3], r0, new Vector3(-1, 0, 0)],
              [r0, c[0], new Vector3(-1, 0, 0)],
            ] as [Vector3, Vector3, Vector3][])
          : ([[c[3], c[0], new Vector3(-1, 0, 0)]] as [Vector3, Vector3, Vector3][])),
      ]
    : [
        [c[0], c[1], new Vector3(0, -1, 0)],
        [c[2], c[3], new Vector3(0, 1, 0)],
        [c[1], r1, new Vector3(1, 0, 0)],
        [r1, c[2], new Vector3(1, 0, 0)],
        [c[3], r0, new Vector3(-1, 0, 0)],
        [r0, c[0], new Vector3(-1, 0, 0)],
      ];
  for (const [from, to, out] of bands) {
    for (const [a, b] of openEdge(from, to, notches))
      mb.face([a, b, down(b), down(a)].map(at), ROOF_TRIM, dir(out));
  }
}

/** Notch edges and the direction from the roof into the opening. */
const NOTCH_SIDES: ["x" | "y", keyof PlanRect, Vector3][] = [
  ["x", "x0", new Vector3(1, 0, 0)],
  ["x", "x1", new Vector3(-1, 0, 0)],
  ["y", "y0", new Vector3(0, 1, 0)],
  ["y", "y1", new Vector3(0, -1, 0)],
];

const onRim = (p: Vector3, L: number, D: number) =>
  p.x < 1e-6 || p.y < 1e-6 || p.x > L - 1e-6 || p.y > D - 1e-6;

/** The part of a convex planar polygon with `axis` above (`sign` 1) or below (-1) `limit`. */
function clip(poly: Vector3[], axis: "x" | "y", limit: number, sign: 1 | -1): Vector3[] {
  const out: Vector3[] = [];
  for (let i = 0; i < poly.length; i++) {
    const a = poly[i];
    const b = poly[(i + 1) % poly.length];
    const da = sign * (a[axis] - limit);
    const db = sign * (b[axis] - limit);
    if (da >= 0) out.push(a);
    if ((da > 0 && db < 0) || (da < 0 && db > 0)) out.push(a.clone().lerp(b, da / (da - db)));
  }
  return out;
}

/**
 * A convex roof plane without its notches (1.7.0: where a gable or dormer rises through it), as
 * convex pieces. No CSG: strips between the notches' edges, clipped above and below them.
 */
export function openPolygon(poly: Vector3[], notches: PlanRect[]): Vector3[][] {
  if (notches.length === 0) return [poly];
  const lo = Math.min(...poly.map((p) => p.x));
  const hi = Math.max(...poly.map((p) => p.x));
  const edges = notches.flatMap((n) => [n.x0, n.x1]).filter((x) => x > lo && x < hi);
  const stops = [lo, ...[...new Set(edges)].sort((a, b) => a - b), hi];
  const out: Vector3[][] = [];
  for (let i = 0; i + 1 < stops.length; i++) {
    const [a, b] = [stops[i], stops[i + 1]];
    if (b - a < 1e-6) continue;
    const strip = clip(clip(poly, "x", a, 1), "x", b, -1);
    const mid = (a + b) / 2;
    let low = -Infinity;
    const inside = notches.filter((n) => n.x0 < mid && mid < n.x1).sort((p, q) => p.y0 - q.y0);
    for (const n of inside) {
      if (n.y0 > low) out.push(clip(clip(strip, "y", low, 1), "y", n.y0, -1));
      low = Math.max(low, n.y1);
    }
    out.push(low === -Infinity ? strip : clip(strip, "y", low, 1));
  }
  return out.filter((p) => p.length >= 3);
}

/** The parts of a roof edge that no notch interrupts. */
function openEdge(a: Vector3, b: Vector3, notches: PlanRect[]): [Vector3, Vector3][] {
  if (notches.length === 0) return [[a, b]];
  const cuts = new Set([0, 1]);
  for (const n of notches)
    for (const [axis, edge] of NOTCH_SIDES)
      if (Math.abs(b[axis] - a[axis]) > 1e-9)
        cuts.add(Math.min(1, Math.max(0, (n[edge] - a[axis]) / (b[axis] - a[axis]))));
  const stops = [...cuts].sort((p, q) => p - q);
  const out: [Vector3, Vector3][] = [];
  const e = 1e-6;
  for (let i = 0; i + 1 < stops.length; i++) {
    const m = a.clone().lerp(b, (stops[i] + stops[i + 1]) / 2);
    const cut = notches.some(
      (n) => m.x > n.x0 - e && m.x < n.x1 + e && m.y > n.y0 - e && m.y < n.y1 + e,
    );
    if (stops[i + 1] - stops[i] > 1e-9 && !cut)
      out.push([a.clone().lerp(b, stops[i]), a.clone().lerp(b, stops[i + 1])]);
  }
  return out;
}

/**
 * The side walls of a dormer (1.7.0): triangles from its eaves down to the main roof, on the
 * line of its front wall's ends, in that wall's finishes. Like gable ends they are derived.
 */
function dormerCheeks(
  mb: MeshBuilder,
  b: { minX: number; minY: number; maxX: number; maxY: number },
  t: number,
  slope: number,
  overhang: number,
  cheeks: NonNullable<Roof["properties"]["cheeks"]>,
  enc: Enclosure,
) {
  const x = [b.minX + overhang, b.maxX - overhang];
  const y = [b.minY + overhang, b.maxY - overhang];
  const top = overhang * slope - t;
  const alongY = cheeks.front === "N" || cheeks.front === "S";
  const near = cheeks.front === "S" || cheeks.front === "W";
  const into = near ? 1 : -1;
  const front = (alongY ? y : x)[near ? 0 : 1];
  const [lo, hi] = alongY ? x : y;
  const T = Math.min(enc.thickness, (hi - lo) / 2 - 0.01);
  const tri = (side: number) =>
    [
      [front, top],
      [front, top - cheeks.height],
      [front + into * cheeks.depth, top],
    ].map(([d, z]) => (alongY ? new Vector3(side, d, z) : new Vector3(d, side, z)));
  const dir = (s: number) => (alongY ? new Vector3(s, 0, 0) : new Vector3(0, s, 0));
  mb.face(tri(lo), enc.outer, dir(-1));
  mb.face(tri(lo + T), enc.inner, dir(1));
  mb.face(tri(hi), enc.outer, dir(1));
  mb.face(tri(hi - T), enc.inner, dir(-1));
}

/**
 * Gable-end infill (V3): the triangle between the top of each gable wall and the roof
 * underside, at the wall's outer face (the verge overhangs it by `overhang`), as thick as the
 * wall, in the wall's finishes. The walls in the model stop at the eaves line; this is the
 * part of them the pitched roof implies.
 */
/** A window in a gable: its rectangle on the end wall at local x = 0 (`start`) or x = L. */
interface GableHole {
  start: boolean;
  y0: number;
  y1: number;
  z0: number;
  z1: number;
}

/** The windows of a roof's gables in the roof's local frame (ridge along local x, depth D). */
function gableHoles(roof: Roof, D: number, index: ModelIndex): GableHole[] {
  return (index.gableWindows.get(roof.id) ?? []).map((w) => {
    const end = w.properties.gable_end;
    const start = end === "W" || end === "S";
    const a = w.position.x;
    const b = a + w.dimensions.width;
    return {
      start,
      y0: start ? D - b : a,
      y1: start ? D - a : b,
      z0: w.position.z,
      z1: w.position.z + w.dimensions.height,
    };
  });
}

/**
 * Where a window in a gable stands: the frame of the derived end wall like that of a wall
 * (x along it, outside on its right, z = 0 at the roof's eaves), its thickness and finishes.
 */
export function gableHost(win: Window, index: ModelIndex) {
  const rel = win.relationships.find((r) => r.kind === "hosted_by");
  const roof = rel ? index.elementsById.get(rel.target_id) : undefined;
  const end = win.properties.gable_end;
  if (roof?.type !== "roof" || !end) return null;
  const enclosure = gableCladding(roof, roofEnclosure(roof, index));
  if (!enclosure) return null;
  const b = bbox(roof.properties.outline.map((p) => [p.x, p.y] as P2));
  const [x, y, turn] = {
    S: [b.minX, b.minY, 0],
    E: [b.maxX, b.minY, Math.PI / 2],
    N: [b.maxX, b.maxY, Math.PI],
    W: [b.minX, b.maxY, -Math.PI / 2],
  }[end];
  const matrix = elementMatrix(roof, index)
    .multiply(new Matrix4().makeTranslation(x, y, 0))
    .multiply(new Matrix4().makeRotationZ(turn))
    .multiply(
      new Matrix4().makeTranslation(
        win.position.x,
        roof.dimensions.overhang + enclosure.thickness / 2,
        win.position.z,
      ),
    );
  return { matrix, ...enclosure };
}

function gableEnds(
  mb: MeshBuilder,
  L: number,
  D: number,
  h: number,
  t: number,
  slope: number,
  overhang: number,
  enc: Enclosure,
  frame: Matrix4,
  high: HighWall[] = [],
  holes: GableHole[] = [],
) {
  const o = Math.min(overhang, D / 2 - 0.01, L / 2 - 0.01);
  const zBase = o * slope - t; // roof underside above the wall's outer face = wall top
  const apex = h - t;
  if (apex - zBase < 0.05) return;
  const at = (x: number, y: number, z: number) => new Vector3(x, y, z).applyMatrix4(frame);
  const dir = (x: number) => new Vector3(x, 0, 0).transformDirection(frame);
  const T = Math.min(enc.thickness, L / 2 - o);
  for (const [xOut, xIn, sign] of [
    [o, o + T, -1],
    [L - o, L - o - T, 1],
  ] as const) {
    const here = high.filter(
      ({ rect }) => Math.max(Math.abs(rect.x0 - xOut), Math.abs(rect.x1 - xOut)) <= enc.thickness,
    );
    const open = holes.filter((w) => w.start === sign < 0);
    if (here.length > 0 || open.length > 0) {
      // Strips between the ends of the high walls and the ridge, each from the wall top up.
      const ys = [o, D / 2, D - o, ...here.flatMap(({ rect }) => [rect.y0, rect.y1])];
      ys.push(...open.flatMap((w) => [w.y0, w.y1]));
      const stops = [...new Set(ys)].sort((a, b) => a - b);
      const under = (y: number) => Math.min(y, D - y) * slope - t;
      for (let i = 0; i + 1 < stops.length; i++) {
        const [a, b] = [stops[i], stops[i + 1]];
        if (b - a < 1e-6) continue;
        const mid = (a + b) / 2;
        const tops = here.filter(({ rect }) => rect.y0 < mid && mid < rect.y1).map((w) => w.top);
        const base = Math.max(zBase, ...tops);
        const hole = open.find((w) => w.y0 < mid && mid < w.y1);
        const strip = (x: number, from: number, toA: number, toB: number) =>
          [at(x, a, from), at(x, b, from), at(x, b, toB), at(x, a, toA)].filter(
            (p, k, all) => p.distanceTo(all[(k + 1) % 4]) > 1e-6,
          );
        // Below and above a window, else the whole height.
        const parts: [number, number, number][] = hole
          ? [
              [base, hole.z0, hole.z0],
              [hole.z1, under(a), under(b)],
            ]
          : [[base, under(a), under(b)]];
        for (const [from, toA, toB] of parts) {
          if (Math.max(toA, toB) - from < 1e-6) continue;
          mb.face(strip(xOut, from, toA, toB), enc.outer, dir(sign));
          mb.face(strip(xIn, from, toA, toB), enc.inner, dir(-sign));
        }
      }
      continue;
    }
    const tri = (x: number) => [at(x, o, zBase), at(x, D - o, zBase), at(x, D / 2, apex)];
    mb.face(tri(xOut), enc.outer, dir(sign)); // facade
    mb.face(tri(xIn), enc.inner, dir(-sign)); // attic side
  }
}

/**
 * Local frame of a shed roof (1.4.0): the eaves run along local x from 0 to L, the plane rises
 * along local +y from the low eaves (y = 0) to the high eaves (y = D) on `high` side.
 */
export function shedFrame(
  high: "N" | "S" | "E" | "W",
  b: { minX: number; minY: number; maxX: number; maxY: number },
): Matrix4 {
  const at = (x: number, y: number, angle: number) =>
    new Matrix4().makeTranslation(x, y, 0).multiply(new Matrix4().makeRotationZ(angle));
  switch (high) {
    case "N":
      return at(b.minX, b.minY, 0);
    case "S":
      return at(b.maxX, b.maxY, Math.PI);
    case "W":
      return at(b.maxX, b.minY, Math.PI / 2);
    case "E":
      return at(b.minX, b.maxY, -Math.PI / 2);
  }
}

/** One sloped plane over L x D rising `slope` per meter along local +y, with soffit and bands. */
function shedRoof(
  mb: MeshBuilder,
  L: number,
  D: number,
  slope: number,
  t: number,
  material: string,
  frame: Matrix4,
) {
  const H = D * slope;
  const c = [
    new Vector3(0, 0, 0),
    new Vector3(L, 0, 0),
    new Vector3(L, D, H),
    new Vector3(0, D, H),
  ];
  const down = (v: Vector3) => new Vector3(v.x, v.y, v.z - t);
  const at = (v: Vector3) => v.clone().applyMatrix4(frame);
  const dir = (v: Vector3) => v.clone().transformDirection(frame);
  const up = new Vector3(0, -slope, 1);
  mb.face(c.map(at), material, dir(up));
  mb.face(c.map(down).map(at), ROOF_TRIM, dir(up.clone().negate()));
  const bands: [Vector3, Vector3, Vector3][] = [
    [c[0], c[1], new Vector3(0, -1, 0)], // low fascia
    [c[2], c[3], new Vector3(0, 1, 0)], // high fascia
    [c[1], c[2], new Vector3(1, 0, 0)], // verges
    [c[3], c[0], new Vector3(-1, 0, 0)],
  ];
  for (const [a, b, out] of bands) {
    mb.face([a, b, down(b), down(a)].map(at), ROOF_TRIM, dir(out));
  }
}

/**
 * The walls a shed roof implies above the eaves line (like gable ends): a triangle on each
 * side wall and a band on the high wall, between the wall top and the roof underside, at the
 * walls' outer faces, in their finishes.
 */
function shedEnds(
  mb: MeshBuilder,
  L: number,
  D: number,
  t: number,
  slope: number,
  overhang: number,
  enc: Enclosure,
  frame: Matrix4,
) {
  const o = Math.min(overhang, D / 2 - 0.01, L / 2 - 0.01);
  const zBase = o * slope - t; // underside above the low wall's outer face = wall top
  const zHigh = (D - o) * slope - t; // underside above the high wall's outer face
  if (zHigh - zBase < 0.05) return;
  const at = (x: number, y: number, z: number) => new Vector3(x, y, z).applyMatrix4(frame);
  const dir = (x: number, y: number) => new Vector3(x, y, 0).transformDirection(frame);
  const T = Math.min(enc.thickness, L / 2 - o, D / 2 - o);
  for (const [xOut, xIn, sign] of [
    [o, o + T, -1],
    [L - o, L - o - T, 1],
  ] as const) {
    const tri = (x: number) => [at(x, o, zBase), at(x, D - o, zBase), at(x, D - o, zHigh)];
    mb.face(tri(xOut), enc.outer, dir(sign, 0));
    mb.face(tri(xIn), enc.inner, dir(-sign, 0));
  }
  // The high wall continues up to the roof: a band across the whole facade.
  const band = (y: number) => [
    at(o, y, zBase),
    at(L - o, y, zBase),
    at(L - o, y, zHigh),
    at(o, y, zHigh),
  ];
  mb.face(band(D - o), enc.outer, dir(0, 1));
  mb.face(band(D - o - T), enc.inner, dir(0, -1));
  // Its top, under the soffit (closed so no gap shows between the band and the roof).
  mb.face(
    [
      at(o, D - o - T, zHigh),
      at(L - o, D - o - T, zHigh),
      at(L - o, D - o, zHigh),
      at(o, D - o, zHigh),
    ],
    enc.outer,
    new Vector3(0, 0, 1),
  );
}
