// Correcting what the scanner marked on a photo (docs/plan-import.md §6.19). Pure: the reading
// goes in, a corrected reading comes out; the server validates it again and rebuilds the house.
// Positions are fractions of the picture. Only the parts edited here are typed; everything else
// in the reading passes through untouched.
import { z } from "zod";

const facadeSchema = z.enum(["front", "rear", "left", "right"]);
export type Facade = z.infer<typeof facadeSchema>;
const n = z.number();

const openingSchema = z.looseObject({
  kind: z.enum(["window", "glass_door", "entrance", "garage_door"]),
  x0: n,
  y0: n,
  x1: n,
  y1: n,
  volume: z.string().nullable().optional(),
  shutters: z.boolean().optional(),
});
export type OpeningKind = z.infer<typeof openingSchema>["kind"];

const roofedSchema = z.looseObject({ volume: z.string(), x0: n, x1: n, eaves_y: n, top_y: n });
const viewSchema = z.looseObject({
  facade: facadeSchema.nullable(),
  ground_y: n,
  boxes: z.array(roofedSchema),
  gables: z.array(roofedSchema),
  openings: z.array(openingSchema),
  checked: z.boolean().optional(),
});
const wallSchema = z.looseObject({
  volume: z.string(),
  facade: facadeSchema,
  left_x: n,
  left_top_y: n,
  left_bottom_y: n,
  right_x: n,
  right_top_y: n,
  right_bottom_y: n,
  openings: z.array(openingSchema),
  checked: z.boolean().optional(),
});
const marksSchema = z.looseObject({
  views: z.array(viewSchema),
  angled: z.array(z.looseObject({ walls: z.array(wallSchema) })).default([]),
  // The user arranged the parts on the plan: their places and sizes are kept (parts-edit.ts).
  placed: z.boolean().optional(),
});
const roofTypeSchema = z.enum(["flat", "gable", "hip", "shed"]);
const volumeSchema = z.looseObject({
  key: z.string(),
  x_m: n,
  y_m: n,
  width_m: n,
  depth_m: n,
  storeys: z.number().int(),
  base_storey: z.number().int().default(0),
  garage: z.boolean().default(false),
  roof: z.looseObject({
    type: roofTypeSchema,
    ridge: z.enum(["along_street", "across_street"]).nullable().optional(),
  }),
});
export type Volume = z.infer<typeof volumeSchema>;

/** Bands, faces, gables, chimneys, openings: each belongs to a part of the house. */
const ofPart = z.array(z.looseObject({ volume: z.string().nullable().optional() })).optional();
const shellSchema = z.looseObject({
  volumes: z.array(volumeSchema).min(1),
  bands: ofPart,
  faces: ofPart,
  gables: ofPart,
  chimneys: ofPart,
  openings: ofPart,
  entrance: z.string().nullable().optional(),
});

const readingSchema = z.looseObject({
  marks: marksSchema.nullable().optional(),
  sheet: z.looseObject({
    building: z.looseObject({
      shell: shellSchema,
      shell_evidence: z.array(z.looseObject({ part: z.string() })).optional(),
    }),
  }),
});
export type EditableReading = z.infer<typeof readingSchema>;

/** The reading as something to correct; null when it is not of pictures of a house. */
export function parseReading(reading: unknown): EditableReading | null {
  const parsed = readingSchema.safeParse(reading);
  return parsed.success ? parsed.data : null;
}

type Path = (string | number)[];
export interface Handle {
  id: string;
  /** What a screen reader calls it, e.g. "front wall of main: top left corner". */
  label: string;
  x: number;
  y: number;
  /** The fields a move of the handle writes. */
  setX: Path[];
  setY: Path[];
}
export interface Shape {
  id: string;
  /** The mark itself. */
  path: Path;
  kind: "wall" | "roof" | "opening";
  label: string;
  points: [number, number][];
  handles: Handle[];
  /** The mark whose openings a new window joins (walls and boxes). */
  owner: Path | null;
}

const OPENING: Record<OpeningKind, string> = {
  window: "window",
  glass_door: "glass door",
  entrance: "front door",
  garage_door: "garage door",
};
const SIDE: Record<Facade, string> = {
  front: "front",
  rear: "back",
  left: "left",
  right: "right",
};

function openingShape(o: z.infer<typeof openingSchema>, path: Path, where: string): Shape {
  const id = path.join(".");
  const label = `${OPENING[o.kind]}, ${where}`;
  const corner = (name: string, xk: "x0" | "x1", yk: "y0" | "y1"): Handle => ({
    id: `${id}.${name}`,
    label: `${label}: ${name} corner`,
    x: o[xk],
    y: o[yk],
    setX: [[...path, xk]],
    setY: [[...path, yk]],
  });
  return {
    id,
    path,
    kind: "opening",
    label,
    points: [
      [o.x0, o.y0],
      [o.x1, o.y0],
      [o.x1, o.y1],
      [o.x0, o.y1],
    ],
    handles: [
      corner("top left", "x0", "y0"),
      corner("top right", "x1", "y0"),
      corner("bottom right", "x1", "y1"),
      corner("bottom left", "x0", "y1"),
    ],
    owner: null,
  };
}

/** Everything that can be corrected, walls first so windows lie above them. */
export function shapesOf(reading: EditableReading): Shape[] {
  const walls: Shape[] = [];
  const openings: Shape[] = [];
  reading.marks?.views.forEach((v, i) => {
    const at: Path = ["marks", "views", i];
    const side = v.facade ? SIDE[v.facade] : "house";
    const roofed = (b: z.infer<typeof roofedSchema>, path: Path, gable: boolean) => {
      const id = path.join(".");
      const middle = (b.x0 + b.x1) / 2;
      const name = gable ? `gable, ${side}` : `${b.volume} wall, ${side}`;
      const h = (what: string, x: number, y: number, setX: Path[], setY: Path[]): Handle => ({
        id: `${id}.${what}`,
        label: `${name}: ${what}`,
        x,
        y,
        setX,
        setY,
      });
      const eaves = [[...path, "eaves_y"]];
      const top = h("roof top", middle, b.top_y, [], [[...path, "top_y"]]);
      const left = h("top left corner", b.x0, b.eaves_y, [[...path, "x0"]], eaves);
      const right = h("top right corner", b.x1, b.eaves_y, [[...path, "x1"]], eaves);
      if (gable) {
        walls.push({
          id,
          path,
          kind: "roof",
          label: name,
          points: [
            [b.x0, b.eaves_y],
            [middle, b.top_y],
            [b.x1, b.eaves_y],
          ],
          handles: [left, top, right],
          owner: null,
        });
        return;
      }
      walls.push({
        id,
        path,
        kind: "wall",
        label: name,
        points: [
          [b.x0, b.eaves_y],
          [b.x1, b.eaves_y],
          [b.x1, v.ground_y],
          [b.x0, v.ground_y],
        ],
        handles: [
          left,
          right,
          h("ground line", middle, v.ground_y, [], [[...at, "ground_y"]]),
          top,
        ],
        owner: at,
      });
    };
    v.boxes.forEach((b, j) => roofed(b, [...at, "boxes", j], false));
    v.gables.forEach((g, j) => roofed(g, [...at, "gables", j], true));
    v.openings.forEach((o, j) => openings.push(openingShape(o, [...at, "openings", j], side)));
  });
  reading.marks?.angled.forEach((a, i) =>
    a.walls.forEach((w, j) => {
      const path: Path = ["marks", "angled", i, "walls", j];
      const id = path.join(".");
      const label = `${w.volume} wall, ${SIDE[w.facade]}`;
      const corner = (side: "left" | "right", end: "top" | "bottom"): Handle => ({
        id: `${id}.${side}.${end}`,
        label: `${label}: ${end} ${side} corner`,
        x: w[`${side}_x`],
        y: w[`${side}_${end}_y`],
        setX: [[...path, `${side}_x`]],
        setY: [[...path, `${side}_${end}_y`]],
      });
      const handles = [
        corner("left", "top"),
        corner("right", "top"),
        corner("right", "bottom"),
        corner("left", "bottom"),
      ];
      walls.push({
        id,
        path,
        kind: "wall",
        label,
        points: handles.map((h) => [h.x, h.y]),
        handles,
        owner: path,
      });
      w.openings.forEach((o, k) =>
        openings.push(openingShape(o, [...path, "openings", k], SIDE[w.facade])),
      );
    }),
  );
  return [...walls, ...openings];
}

type Node = Record<string | number, unknown>;

function put<T>(root: T, path: Path, value: unknown): T {
  const [key, ...rest] = path;
  if (key === undefined) return value as T;
  const copy = (Array.isArray(root) ? [...root] : { ...root }) as Node;
  copy[key] = put(copy[key], rest, value);
  return copy as T;
}

function get(root: unknown, path: Path): unknown {
  return path.reduce<unknown>((node, key) => (node as Node | undefined)?.[key], root);
}

const MIN = 0.004;
const clamp = (v: number) => Math.round(Math.min(1, Math.max(0, v)) * 1e5) / 1e5;

/** No mark is turned inside out: the server would drop it. */
function sound(reading: EditableReading): boolean {
  const m = reading.marks;
  if (!m) return true;
  const opening = (o: { x0: number; y0: number; x1: number; y1: number }) =>
    o.x1 - o.x0 >= MIN && o.y1 - o.y0 >= MIN;
  return (
    m.views.every(
      (v) =>
        v.boxes.every(
          (b) => b.x1 - b.x0 >= MIN && b.eaves_y >= b.top_y && v.ground_y - b.eaves_y >= 0.02,
        ) &&
        v.gables.every((g) => g.x1 - g.x0 >= MIN && g.eaves_y >= g.top_y) &&
        v.openings.every(opening),
    ) &&
    m.angled.every((a) =>
      a.walls.every(
        (w) =>
          w.right_x - w.left_x >= 0.011 &&
          w.left_bottom_y - w.left_top_y >= 0.021 &&
          w.right_bottom_y - w.right_top_y >= 0.021 &&
          w.openings.every(opening),
      ),
    )
  );
}

/** A wall whose edges the user moved is taken at their word; a moved window says nothing of it. */
function checked(reading: EditableReading, path: Path): EditableReading {
  if (path.includes("openings")) return reading;
  const mark = path[1] === "views" ? path.slice(0, 3) : path.slice(0, 5);
  return put(reading, [...mark, "checked"], true);
}

/** The reading with a handle moved to (x, y); unchanged where that would turn the mark over. */
export function moveHandle(
  reading: EditableReading,
  shape: Shape,
  handle: Handle,
  x: number,
  y: number,
): EditableReading {
  let next = reading;
  for (const p of handle.setX) next = put(next, p, clamp(x));
  for (const p of handle.setY) next = put(next, p, clamp(y));
  return sound(next) ? checked(next, shape.path) : reading;
}

/** A window or door moved as a whole, kept inside the picture. */
export function moveOpening(
  reading: EditableReading,
  shape: Shape,
  dx: number,
  dy: number,
): EditableReading {
  const o = openingSchema.parse(get(reading, shape.path));
  const by = (d: number, lo: number, hi: number) => Math.min(1 - hi, Math.max(-lo, d));
  const mx = by(dx, o.x0, o.x1);
  const my = by(dy, o.y0, o.y1);
  return put(reading, shape.path, {
    ...o,
    x0: clamp(o.x0 + mx),
    x1: clamp(o.x1 + mx),
    y0: clamp(o.y0 + my),
    y1: clamp(o.y1 + my),
  });
}

/** Without this mark (a wall takes its windows along; a view keeps its other marks). */
export function removeShape(reading: EditableReading, shape: Shape): EditableReading {
  const list = shape.path.slice(0, -1);
  const index = shape.path[shape.path.length - 1];
  const next = put(
    reading,
    list,
    (get(reading, list) as unknown[]).filter((_, i) => i !== index),
  );
  if (!next.marks) return next;
  // Views and photos nothing is marked on any more say nothing about their side.
  return {
    ...next,
    marks: {
      ...next.marks,
      views: next.marks.views.filter((v) => v.boxes.length > 0 || v.openings.length > 0),
      angled: next.marks.angled.filter((a) => a.walls.length > 0),
    },
  };
}

/** A new window in the middle of a wall. */
export function addWindow(reading: EditableReading, wall: Shape): EditableReading {
  if (!wall.owner) return reading;
  const xs = wall.points.map((p) => p[0]);
  const ys = wall.points.map((p) => p[1]);
  const [x0, x1] = [Math.min(...xs), Math.max(...xs)];
  const [y0, y1] = [Math.min(...ys), Math.max(...ys)];
  const [cx, cy] = [(x0 + x1) / 2, (y0 + y1) / 2];
  const [w, h] = [Math.max(MIN, (x1 - x0) * 0.08), Math.max(MIN, (y1 - y0) * 0.12)];
  const list: Path = [...wall.owner, "openings"];
  const opening = {
    kind: "window",
    x0: clamp(cx - w),
    x1: clamp(cx + w),
    y0: clamp(cy - h),
    y1: clamp(cy + h),
  };
  return put(reading, list, [...(get(reading, list) as unknown[]), opening]);
}

export interface Area {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

/** A new wall in the middle of the part of the picture shown, for the user to drag into place. */
export function addWall(
  reading: EditableReading,
  volume: string,
  facade: Facade,
  area: Area,
): EditableReading {
  const at = (a: number, b: number, share: number) => clamp(a + (b - a) * share);
  const [left, right] = [at(area.x0, area.x1, 0.3), at(area.x0, area.x1, 0.7)];
  const [top, bottom] = [at(area.y0, area.y1, 0.35), at(area.y0, area.y1, 0.7)];
  const wall: z.infer<typeof wallSchema> = {
    volume,
    facade,
    left_x: left,
    left_top_y: top,
    left_bottom_y: bottom,
    right_x: right,
    right_top_y: top,
    right_bottom_y: bottom,
    openings: [],
    checked: true,
  };
  const marks = reading.marks ?? { views: [], angled: [] };
  const inArea = (x: number, y: number) =>
    x >= area.x0 && x <= area.x1 && y >= area.y0 && y <= area.y1;
  // Walls of one photo belong together (their windows go to the wall they lie on).
  const photo = marks.angled.findIndex(
    (a) => a.walls.length < 6 && a.walls.some((w) => inArea(w.left_x, w.left_bottom_y)),
  );
  const angled =
    photo >= 0
      ? marks.angled.map((a, i) => (i === photo ? { ...a, walls: [...a.walls, wall] } : a))
      : [...marks.angled, { walls: [wall] }].slice(0, 4);
  return { ...reading, marks: { ...marks, angled } };
}

export function setOpeningKind(
  reading: EditableReading,
  shape: Shape,
  kind: OpeningKind,
): EditableReading {
  return put(reading, [...shape.path, "kind"], kind);
}

/** Shutters beside a window or glass door, or none. */
export function setShutters(
  reading: EditableReading,
  shape: Shape,
  shutters: boolean,
): EditableReading {
  return put(reading, [...shape.path, "shutters"], shutters);
}

export function hasShutters(reading: EditableReading, shape: Shape): boolean {
  return openingSchema.parse(get(reading, shape.path)).shutters ?? false;
}

export function openingKind(reading: EditableReading, shape: Shape): OpeningKind {
  return openingSchema.parse(get(reading, shape.path)).kind;
}

/** The part of the house and the side a wall at an angle belongs to; null for other marks. */
export function wallOf(
  reading: EditableReading,
  shape: Shape,
): { volume: string; facade: Facade } | null {
  if (shape.path[1] !== "angled" || shape.kind !== "wall") return null;
  const w = wallSchema.parse(get(reading, shape.path));
  return { volume: w.volume, facade: w.facade };
}

export function setWallOf(
  reading: EditableReading,
  shape: Shape,
  to: { volume?: string; facade?: Facade },
): EditableReading {
  const w = wallSchema.parse(get(reading, shape.path));
  return put(reading, shape.path, { ...w, ...to, checked: true });
}

export type RoofChoice = "flat" | "gable_along" | "gable_across" | "hip" | "shed";

export function roofChoice(v: Volume): RoofChoice {
  if (v.roof.type !== "gable") return v.roof.type;
  return v.roof.ridge === "across_street" ? "gable_across" : "gable_along";
}

export function volumesOf(reading: EditableReading): Volume[] {
  return reading.sheet.building.shell.volumes;
}

function setVolume(reading: EditableReading, key: string, change: (v: Volume) => Volume) {
  return put(
    reading,
    ["sheet", "building", "shell", "volumes"],
    volumesOf(reading).map((v) => (v.key === key ? change(v) : v)),
  );
}

/** Another roof for a part of the house. What was read about the old roof's shape goes. */
export function setRoof(
  reading: EditableReading,
  key: string,
  choice: RoofChoice,
): EditableReading {
  return setVolume(reading, key, (v) => ({
    ...v,
    roof: {
      ...v.roof,
      type: choice === "gable_along" || choice === "gable_across" ? "gable" : choice,
      ridge:
        choice === "gable_across"
          ? "across_street"
          : choice === "gable_along"
            ? "along_street"
            : null,
      high_side: null,
      ...(choice === "flat" ? { pitch_deg: null, eaves_m: null } : {}),
    },
  }));
}

export function setStoreys(
  reading: EditableReading,
  key: string,
  storeys: number,
): EditableReading {
  return setVolume(reading, key, (v) => ({
    ...v,
    storeys: Math.min(3 - v.base_storey, Math.max(1, storeys)),
  }));
}
