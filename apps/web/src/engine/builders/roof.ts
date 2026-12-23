import { Matrix4, Vector2, Vector3 } from "three";

import type { BoxFaces, MeshBuilder } from "../geometry/mesh-builder";
import { coloredMaterialKey } from "../materials/material-cache";
import { bbox, ensureCCW, type P2 } from "../math/polygon";
import { elementMatrix } from "../math/transform";
import type { ModelIndex } from "../model/model-index";
import type { Roof, Wall } from "../model/types";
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

/**
 * The exterior walls a roof bears on (`supports` relationships), lowest id first. Parapets and
 * gable-end infill take their finishes, so they read as the wall continuing up to the roof.
 */
export function roofEnclosure(roof: Roof, index: ModelIndex): Enclosure | null {
  const walls: Wall[] = [];
  for (const el of index.elementsById.values()) {
    if (el.type !== "wall" || el.properties.wall_kind !== "exterior") continue;
    if (el.relationships.some((r) => r.kind === "supports" && r.target_id === roof.id))
      walls.push(el);
  }
  walls.sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  const w = walls[0];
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
  const key = contentKey("roof", roof.dimensions, roof.properties, material, enclosure);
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
    pitchedRoof(mb, L, D, h, t, hip, material, frame, cut);
    if (!hip && enclosure) {
      gableEnds(mb, L, D, h, t, Math.tan(pitch), roof.dimensions.overhang, enclosure, frame);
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
    mb.face(poly.map(at), material, dir(out));
    mb.face(poly.map(down).map(at), ROOF_TRIM, dir(out.clone().negate()));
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
  for (const [a, b, out] of bands) {
    mb.face([a, b, down(b), down(a)].map(at), ROOF_TRIM, dir(out));
  }
}

/**
 * Gable-end infill (V3): the triangle between the top of each gable wall and the roof
 * underside, at the wall's outer face (the verge overhangs it by `overhang`), as thick as the
 * wall, in the wall's finishes. The walls in the model stop at the eaves line; this is the
 * part of them the pitched roof implies.
 */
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
