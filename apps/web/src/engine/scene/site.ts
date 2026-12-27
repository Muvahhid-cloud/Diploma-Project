// Site context around the building (not part of the BuildingModel): the ground disc and the
// site plan (V2). Pure and
// deterministic. The disc lies in its local XY plane; the viewer lays it flat in world space.
import { type Box3, CircleGeometry, Vector2, Vector3 } from "three";

import { fnv1a } from "../builders/common";
import { type BuiltMesh, MeshBuilder } from "../geometry/mesh-builder";
import { openingMatrix } from "../math/transform";
import type { ModelIndex } from "../model/model-index";
import type { Door, Stair } from "../model/types";

/** Top of the ground disc under a house that stands on the ground, just below its floor (m). */
export const GROUND_TOP = -0.05;

/** How far the ground lies below the ground floor (schema 1.7.0; 0 on the ground). The site is
 * planned with its ground at 0 and moved down by this much. */
export function groundDepth(index: ModelIndex): number {
  let depth = 0;
  for (const e of index.elementsById.values())
    if (e.type === "slab") depth = Math.max(depth, e.properties.base?.height ?? 0);
  return depth;
}

/** Ground disc radius for a model's bounds (meters): generous, so the horizon stays distant. */
export function siteRadius(bounds: Box3): number {
  const r = Math.max(bounds.getSize(new Vector3()).length() / 2, 5);
  return Math.max(60, r * 6);
}

/**
 * Disc of `radius` meters whose UVs are the local position in meters (1 UV unit = 1 m), like
 * every building mesh, so the library's `tile_size_m` applies unchanged.
 */
export function groundDiscGeometry(radius: number, segments = 96): CircleGeometry {
  const g = new CircleGeometry(radius, segments);
  const pos = g.getAttribute("position");
  const uv = g.getAttribute("uv");
  for (let i = 0; i < pos.count; i++) uv.setXY(i, pos.getX(i), pos.getY(i));
  uv.needsUpdate = true;
  return g;
}

// ---------------------------------------------------------------------------------------------
// Site plan (V2): path, driveway, plants and a low street fence, in MODEL space (Z-up, meters).
// Environment only — never part of the BuildingModel. Derived deterministically from the model:
// the entrance and garage doors (door_kind), their host walls and the building's bounds. No
// randomness: variation (plant heights, rotations, species) comes from a stable hash of the slot.

/** Street edge distance south of the building (meters). */
export const STREET_SETBACK = 7;
const LANDING = 1.5;
const PATH_MIN_WIDTH = 1.2;
const DRIVEWAY_MARGIN = 0.8;
const TREE_CLEARANCE = 2.4;
const BUSH_CLEARANCE = 0.9;
const BUSH_SPACING = 2.4;

export type P2 = [number, number];

export interface SiteStrip {
  kind: "path" | "driveway" | "parking";
  /** Centre line from the door's facade point to the street edge. */
  points: P2[];
  width: number;
  /** The door the strip serves ("" for a parking area without a garage). */
  doorId: string;
}

export interface SitePlant {
  kind: "tree" | "bush";
  /** Slot index: stable, so the same model yields the same plants. */
  slot: number;
  x: number;
  y: number;
  height: number;
  rotation: number;
}

/** A ground light washing the facade (design.site.facade_uplights, 1.4.0). */
export interface SiteUplight {
  x: number;
  y: number;
  /** Unit outward direction of the facade it lights (plan). */
  out: P2;
}

export interface SitePlan {
  streetY: number;
  strips: SiteStrip[];
  plants: SitePlant[];
  /** Fence runs along the street edge, split where strips cross. */
  fence: [P2, P2][];
  /** Pond outline (design.site.pond, 1.4.0), counter-clockwise; null without a pond. */
  pond: P2[] | null;
  uplights: SiteUplight[];
}

/** Stable pseudo-random fraction in [0, 1) for a key (FNV-1a; no global state, no clock). */
export function hashFraction(key: string): number {
  return parseInt(fnv1a(key), 16) / 0x100000000;
}

interface DoorOnFacade {
  id: string;
  width: number;
  point: P2; // centre of the opening on the facade (outer) face
  out: P2; // unit outward direction in plan
}

interface StairFoot {
  point: P2; // middle of the first riser
  out: P2; // away from the house
  top: P2; // middle of the arrival
  width: number;
}

/** Outside stairs of a raised house (1.7.0). */
function outsideStairs(index: ModelIndex): StairFoot[] {
  return [...index.elementsById.values()]
    .filter((e): e is Stair => e.type === "stair" && e.properties.outside === true)
    .sort((a, b) => (a.id < b.id ? -1 : 1))
    .map((s) => {
      const [c, n] = [Math.cos(s.rotation.z), Math.sin(s.rotation.z)];
      const { width, run_length: run } = s.dimensions;
      const x = s.position.x - (n * width) / 2;
      const y = s.position.y + (c * width) / 2;
      return {
        point: [round(x), round(y)],
        out: [round(-c), round(-n)],
        top: [round(x + c * run), round(y + n * run)],
        width,
      };
    });
}

/** The house in plan: without its outside stairs, which reach far into the garden. */
function houseBounds(index: ModelIndex, bounds: Box3, stairs: StairFoot[]): Box3 {
  const out = bounds.clone();
  for (const s of stairs) {
    if (s.out[1] < -0.7) out.min.y = Math.max(out.min.y, s.top[1]);
    if (s.out[1] > 0.7) out.max.y = Math.min(out.max.y, s.top[1]);
    if (s.out[0] < -0.7) out.min.x = Math.max(out.min.x, s.top[0]);
    if (s.out[0] > 0.7) out.max.x = Math.min(out.max.x, s.top[0]);
  }
  return out;
}

/** The stair that leads up to a door: in front of it, going the same way. */
function stairTo(d: DoorOnFacade, stairs: StairFoot[]): StairFoot | undefined {
  return stairs.find(
    (s) =>
      s.out[0] * d.out[0] + s.out[1] * d.out[1] > 0.9 &&
      Math.hypot(s.top[0] - d.point[0], s.top[1] - d.point[1]) < 6,
  );
}

function doorsOfKind(index: ModelIndex, kind: string): DoorOnFacade[] {
  const out: DoorOnFacade[] = [];
  const doors = [...index.elementsById.values()]
    .filter((e): e is Door => e.type === "door" && e.properties.door_kind === kind)
    .sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  for (const door of doors) {
    const host = index.hostOf.get(door.id);
    if (!host || host.type !== "wall") continue;
    const m = openingMatrix(door, host, index);
    const t = host.dimensions.thickness;
    // Exterior = right face (-v) for counter-clockwise exterior walls.
    const p = new Vector3(door.dimensions.width / 2, -t / 2, 0).applyMatrix4(m);
    const q = new Vector3(door.dimensions.width / 2, -t / 2 - 1, 0).applyMatrix4(m);
    const len = Math.hypot(q.x - p.x, q.y - p.y) || 1;
    out.push({
      id: door.id,
      width: door.dimensions.width,
      point: [round(p.x), round(p.y)],
      out: [round((q.x - p.x) / len), round((q.y - p.y) / len)],
    });
  }
  return out;
}

/** Centre line from a facade point to the street, going around the building when needed. */
function routeToStreet(d: DoorOnFacade, bounds: Box3, streetY: number): P2[] {
  const [px, py] = d.point;
  const [nx, ny] = d.out;
  const land: P2 = [round(px + nx * LANDING), round(py + ny * LANDING)];
  if (ny < -0.7) return [d.point, [px, streetY]]; // street-side door: straight
  if (Math.abs(nx) > 0.7) return [d.point, land, [land[0], streetY]]; // side door
  // Garden-side door: walk around the nearer end of the building.
  const left = bounds.min.x - LANDING;
  const right = bounds.max.x + LANDING;
  const sideX = Math.abs(px - left) <= Math.abs(right - px) ? left : right;
  return [d.point, land, [round(sideX), land[1]], [round(sideX), streetY]];
}

function distanceToStrip(x: number, y: number, s: SiteStrip): number {
  let best = Infinity;
  for (let i = 0; i + 1 < s.points.length; i++) {
    const [ax, ay] = s.points[i];
    const [bx, by] = s.points[i + 1];
    const dx = bx - ax;
    const dy = by - ay;
    const l2 = dx * dx + dy * dy || 1;
    const k = Math.max(0, Math.min(1, ((x - ax) * dx + (y - ay) * dy) / l2));
    best = Math.min(best, Math.hypot(x - (ax + k * dx), y - (ay + k * dy)));
  }
  return best - s.width / 2;
}

function round(v: number): number {
  return Math.round(v * 1000) / 1000;
}

/** Pond outline: an organic oval of `w` x `d` around (cx, cy), lobes from a stable hash. */
function pondOutline(cx: number, cy: number, w: number, d: number, alongX: boolean): P2[] {
  const n = 40;
  const out: P2[] = [];
  const rx = (alongX ? w : d) / 2;
  const ry = (alongX ? d : w) / 2;
  for (let i = 0; i < n; i++) {
    const a = (2 * Math.PI * i) / n;
    const wobble =
      1 +
      0.08 * Math.sin(3 * a + hashFraction("pond:a") * 6) +
      0.05 * Math.sin(5 * a + hashFraction("pond:b") * 6);
    out.push([round(cx + rx * wobble * Math.cos(a)), round(cy + ry * wobble * Math.sin(a))]);
  }
  return out;
}

/** Uplights every ~3 m along the street and garden facades, clear of doors and strips. */
function planUplights(bounds: Box3, strips: SiteStrip[], doors: DoorOnFacade[]): SiteUplight[] {
  const { min, max } = bounds;
  const out: SiteUplight[] = [];
  const width = max.x - min.x;
  const n = Math.max(2, Math.round(width / 3));
  for (const [y, oy] of [
    [min.y - 0.35, -1],
    [max.y + 0.35, 1],
  ] as const) {
    for (let i = 0; i < n; i++) {
      const x = min.x + (width * (i + 0.5)) / n;
      if (strips.some((st) => distanceToStrip(x, y, st) < 0.4)) continue;
      if (doors.some((d) => Math.hypot(d.point[0] - x, d.point[1] - y) < d.width / 2 + 0.6))
        continue;
      out.push({ x: round(x), y: round(y), out: [0, oy] });
    }
  }
  return out.slice(0, 16);
}

/** The site around a building. Same model + bounds => identical plan. */
export function planSite(index: ModelIndex, sceneBounds: Box3): SitePlan {
  const stairs = outsideStairs(index);
  const bounds = houseBounds(index, sceneBounds, stairs);
  const { min, max } = bounds;
  const site = index.model.design?.site ?? null;
  // A plot's front setback brings the street closer (never nearer than 4 m).
  const setback = site?.plot_depth_m ? Math.max(4, site.setback_front_m + 1.5) : STREET_SETBACK;
  const streetY = round(min.y - setback);
  const strips: SiteStrip[] = [];
  for (const d of doorsOfKind(index, "entrance")) {
    const stair = stairTo(d, stairs);
    const from = stair ? { ...d, point: stair.point, width: stair.width } : d;
    strips.push({
      kind: "path",
      points: routeToStreet(from, bounds, streetY),
      width: stair ? stair.width : round(Math.max(PATH_MIN_WIDTH, d.width + 0.4)),
      doorId: d.id,
    });
  }
  const garages = doorsOfKind(index, "garage");
  for (const d of garages) {
    strips.push({
      kind: "driveway",
      points: routeToStreet(d, bounds, streetY),
      width: round(d.width + 2 * DRIVEWAY_MARGIN),
      doorId: d.id,
    });
  }
  if (site?.parking && garages.length === 0) {
    // A parking pad on the street side, at the end of the facade away from the entrance path.
    const pathX = strips.find((st) => st.kind === "path")?.points[0][0] ?? min.x;
    const x = pathX - min.x < max.x - pathX ? max.x - 1.75 : min.x + 1.75;
    strips.push({
      kind: "parking",
      points: [
        [round(x), round(min.y - 0.6)],
        [round(x), streetY],
      ],
      width: 3.5,
      doorId: "",
    });
  }

  const clearOfStairs = (x: number, y: number, clearance: number) =>
    stairs.every(
      (s) =>
        distanceToStrip(x, y, {
          kind: "path",
          points: [s.top, s.point],
          width: s.width,
          doorId: "",
        }) > clearance,
    );
  const free = (x: number, y: number, clearance: number, margin: number) =>
    !(x > min.x - margin && x < max.x + margin && y > min.y - margin && y < max.y + margin) &&
    strips.every((s) => distanceToStrip(x, y, s) > clearance) &&
    clearOfStairs(x, y, clearance) &&
    y > streetY + 1;

  const plants: SitePlant[] = [];
  // Clear of the facades by more than a crown radius (~2.4 m), so crowns never cut a wall.
  const pond = site?.pond ?? null;
  let pondPts: P2[] | null = null;
  if (pond) {
    const gap = pond.distance_m;
    const cx = (min.x + max.x) / 2;
    const cy = (min.y + max.y) / 2;
    const [px, py, alongX] =
      pond.side === "rear"
        ? [cx, max.y + gap + pond.depth_m / 2, true]
        : pond.side === "front"
          ? [cx, min.y - gap - pond.depth_m / 2, true]
          : pond.side === "left"
            ? [min.x - gap - pond.depth_m / 2, cy, false]
            : [max.x + gap + pond.depth_m / 2, cy, false];
    pondPts = pondOutline(px, py, pond.width_m, pond.depth_m, alongX);
  }
  const inPond = (x: number, y: number, clearance: number) => {
    if (!pondPts) return false;
    const xs = pondPts.map((q) => q[0]);
    const ys = pondPts.map((q) => q[1]);
    return (
      x > Math.min(...xs) - clearance &&
      x < Math.max(...xs) + clearance &&
      y > Math.min(...ys) - clearance &&
      y < Math.max(...ys) + clearance
    );
  };
  const treeSlots: P2[] = [
    [min.x - 4.2, min.y - 4.0],
    [max.x + 4.6, min.y - 4.4],
    [min.x - 4.0, max.y + 4.6],
    [max.x + 4.4, max.y + 4.0],
    [min.x - 7.5, (min.y + max.y) / 2],
    [max.x + 7.5, (min.y + max.y) / 2 + 1],
    [min.x - 9.0, max.y + 9.0],
    [max.x + 9.0, max.y + 8.0],
  ];
  const wanted = site?.trees ?? 4;
  let placed = 0;
  treeSlots.forEach(([x, y], slot) => {
    if (placed >= wanted) return;
    if (inPond(x, y, 2.5)) return;
    if (!free(x, y, TREE_CLEARANCE, 3.5)) return;
    const f = hashFraction(`tree:${slot}`);
    placed += 1;
    plants.push({
      kind: "tree",
      slot,
      x: round(x),
      y: round(y),
      height: round(4.2 + 1.4 * f),
      rotation: round(hashFraction(`tree-rot:${slot}`) * Math.PI * 2),
    });
  });
  // A hedge-like row of shrubs along the street facade, clear of the path and the driveway.
  const by = min.y - 1.0;
  const count = Math.max(0, Math.floor((max.x - min.x - 1.2) / BUSH_SPACING) + 1);
  for (let i = 0; i < count; i++) {
    const x = min.x + 0.6 + i * BUSH_SPACING;
    if (!strips.every((s) => distanceToStrip(x, by, s) > BUSH_CLEARANCE)) continue;
    if (!clearOfStairs(x, by, BUSH_CLEARANCE)) continue;
    plants.push({
      kind: "bush",
      slot: 100 + i,
      x: round(x),
      y: round(by),
      height: round(0.8 + 0.5 * hashFraction(`bush:${i}`)),
      rotation: round(hashFraction(`bush-rot:${i}`) * Math.PI * 2),
    });
  }

  // Low fence on the street edge, open where a strip reaches the street.
  const fy = round(streetY + 0.4);
  const x0 = round(min.x - 8);
  const x1 = round(max.x + 8);
  const gaps = strips
    .map((s) => {
      const end = s.points[s.points.length - 1];
      return [round(end[0] - s.width / 2 - 0.3), round(end[0] + s.width / 2 + 0.3)] as P2;
    })
    .sort((a, b) => a[0] - b[0]);
  const fence: [P2, P2][] = [];
  let cursor = x0;
  for (const [g0, g1] of gaps) {
    if (g0 > cursor)
      fence.push([
        [cursor, fy],
        [g0, fy],
      ]);
    cursor = Math.max(cursor, g1);
  }
  if (x1 > cursor)
    fence.push([
      [cursor, fy],
      [x1, fy],
    ]);
  const uplights = site?.facade_uplights
    ? planUplights(bounds, strips, doorsOfKind(index, "entrance"))
    : [];
  return { streetY, strips, plants, fence, pond: pondPts, uplights };
}

const WATER_TOP = -0.03; // just above the ground disc (GROUND_Y = -0.05)

/** Pond geometry (model space): the water surface and a low grassy bank ring. */
export function buildPondMesh(outline: P2[]): BuiltMesh {
  const mb = new MeshBuilder();
  const pts = outline.map(([x, y]) => new Vector2(x, y));
  mb.prism(pts, [], WATER_TOP - 0.02, WATER_TOP, {
    top: "water",
    bottom: "water",
    side: "site_grass",
  });
  const cx = outline.reduce((a, q) => a + q[0], 0) / outline.length;
  const cy = outline.reduce((a, q) => a + q[1], 0) / outline.length;
  const ring = outline.map(([x, y]) => {
    const dx = x - cx;
    const dy = y - cy;
    const r = Math.hypot(dx, dy) || 1;
    return new Vector2(x + (dx / r) * 0.6, y + (dy / r) * 0.6);
  });
  mb.prism(ring, [pts], WATER_TOP - 0.02, WATER_TOP + 0.01, {
    top: "site_grass",
    bottom: "site_grass",
    side: "site_grass",
  });
  return mb.build();
}

const STRIP_TOP = -0.015; // a little above the ground disc (GROUND_Y = -0.05), below the FFL
const FENCE_HEIGHT = 0.9;

/**
 * Site geometry (model space, Z-up) as one mesh with a group per library material: paving
 * strips (`site_paving`, UVs in meters) and the fence (`wood`). Plants are glTF models placed
 * by the viewer from `plan.plants`.
 */
export function buildSiteMesh(plan: SitePlan): BuiltMesh {
  const mb = new MeshBuilder();
  const paving = { top: "site_paving", bottom: "site_paving", side: "site_paving" };
  for (const s of plan.strips) {
    for (let i = 0; i + 1 < s.points.length; i++) {
      const [ax, ay] = s.points[i];
      const [bx, by] = s.points[i + 1];
      const len = Math.hypot(bx - ax, by - ay);
      if (len < 1e-6) continue;
      const ux = (bx - ax) / len;
      const uy = (by - ay) / len;
      // Extend joints by half the width so consecutive segments overlap at corners.
      const e0 = i > 0 ? s.width / 2 : 0;
      const e1 = i + 2 < s.points.length ? s.width / 2 : 0;
      const sx = ax - ux * e0;
      const sy = ay - uy * e0;
      const ex = bx + ux * e1;
      const ey = by + uy * e1;
      const nx = -uy * (s.width / 2);
      const ny = ux * (s.width / 2);
      const outline = [
        new Vector2(sx + nx, sy + ny),
        new Vector2(sx - nx, sy - ny),
        new Vector2(ex - nx, ey - ny),
        new Vector2(ex + nx, ey + ny),
      ];
      // Segments are offset by a hair in height so overlapping corners never z-fight.
      const top = STRIP_TOP - i * 0.001;
      mb.prism(outline, [], top - 0.04, top, paving);
    }
  }
  for (const u of plan.uplights) {
    // A small matte black ground fixture (the light itself is drawn by the viewer).
    mb.box([0.14, 0.14, 0.08], [u.x, u.y, STRIP_TOP + 0.04], "metal_black");
  }
  for (const [[ax, ay], [bx]] of plan.fence) {
    const len = bx - ax;
    if (len < 0.2) continue;
    const posts = Math.max(1, Math.round(len / 2));
    for (let i = 0; i <= posts; i++) {
      const x = ax + (len * i) / posts;
      mb.box([0.08, 0.08, FENCE_HEIGHT], [x, ay, FENCE_HEIGHT / 2 - 0.05], "wood");
    }
    for (const z of [0.35, 0.75]) mb.box([len, 0.04, 0.09], [ax + len / 2, ay, z], "wood");
  }
  return mb.build();
}
