import { type BufferGeometry, Vector3 } from "three";
import { describe, expect, it } from "vitest";

import { parseBuildingModel } from "../model/parse";
import { buildScene } from "../scene/build-scene";
import {
  bySemanticKey,
  generatedModelJson,
  generatedShellModelJson,
  generatedTModelJson,
} from "../test-fixtures";
import { openPolygon, ROOF_TRIM, roofEnclosure } from "./roof";

function vertices(geometry: BufferGeometry, group: number): Vector3[] {
  const pos = geometry.getAttribute("position");
  const g = geometry.groups[group];
  const out: Vector3[] = [];
  for (let i = g.start; i < g.start + g.count; i++)
    out.push(new Vector3().fromBufferAttribute(pos, i));
  return out;
}

describe("roof detailing (V3)", () => {
  it("closes gable ends with the supporting wall's finishes, under the roof", () => {
    const index = parseBuildingModel(generatedTModelJson());
    const scene = buildScene(index);
    const gables = [...index.elementsById.values()].filter(
      (e) => e.type === "roof" && e.properties.roof_type === "gable",
    );
    expect(gables.length).toBeGreaterThan(0);
    for (const roof of gables) {
      if (roof.type !== "roof") continue;
      const enc = roofEnclosure(roof, index)!;
      expect(enc).not.toBeNull();
      const d = scene.byElement.get(roof.id)![0];
      expect(d.materials).toContain(enc.outer);
      expect(d.materials).toContain(ROOF_TRIM);
      // The infill (facade finish) stays below the roof covering, never above the ridge.
      const covering = vertices(d.geometry, d.materials.indexOf(roof.material_id!));
      const infill = vertices(d.geometry, d.materials.indexOf(enc.outer));
      const ridge = Math.max(...covering.map((v) => v.z));
      expect(Math.max(...infill.map((v) => v.z))).toBeLessThan(ridge);
      // Starts at the wall top: the roof underside above the wall's outer face.
      const slope = Math.tan((roof.properties.pitch_deg * Math.PI) / 180);
      const wallTop = roof.dimensions.overhang * slope - roof.dimensions.thickness;
      expect(Math.min(...infill.map((v) => v.z))).toBeCloseTo(wallTop, 5);
      expect(infill.length % 3).toBe(0);
    }
  });

  it("carries the facade up into flat-roof parapets with a trim coping", () => {
    const index = parseBuildingModel(generatedModelJson());
    const scene = buildScene(index);
    const flat = [...index.elementsById.values()].filter(
      (e) =>
        e.type === "roof" && e.properties.roof_type === "flat" && e.properties.parapet_height > 0,
    );
    expect(flat.length).toBeGreaterThan(0);
    for (const roof of flat) {
      if (roof.type !== "roof") continue;
      const enc = roofEnclosure(roof, index)!;
      const d = scene.byElement.get(roof.id)![0];
      expect(d.materials).toEqual(expect.arrayContaining([enc.outer, ROOF_TRIM, roof.material_id]));
      // Coping is the highest part of the roof element.
      const trimTop = Math.max(
        ...vertices(d.geometry, d.materials.indexOf(ROOF_TRIM)).map((v) => v.z),
      );
      expect(trimTop).toBeCloseTo(roof.properties.parapet_height, 6);
    }
  });

  it("is deterministic", () => {
    const a = buildScene(parseBuildingModel(generatedTModelJson()));
    const b = buildScene(parseBuildingModel(generatedTModelJson()));
    for (const [i, d] of a.descriptors.entries()) {
      if (d.key.includes("roof")) continue;
      expect(b.descriptors[i].geometryKey).toBe(d.geometryKey);
    }
    const roofs = (s: typeof a) =>
      s.descriptors
        .filter((d) => s.index.elementsById.get(d.elementId)?.type === "roof")
        .map((d) => Array.from(d.geometry.getAttribute("position").array).join(","));
    expect(roofs(b)).toEqual(roofs(a));
  });
});

describe("shed roof (1.4.0)", () => {
  it.each(["N", "S", "E", "W"] as const)(
    "rises to its high side %s, with infill under it and nothing above the high eaves",
    (high) => {
      const model = generatedModelJson();
      const main = model.elements.find((e) => e.type === "roof" && e.semantic_key === "roof:main")!;
      if (main.type !== "roof") throw new Error("no main roof");
      main.properties = {
        ...main.properties,
        roof_type: "shed",
        pitch_deg: 10,
        high_side: high,
        ridge_axis: high === "N" || high === "S" ? "x" : "y",
        parapet_height: 0,
      };
      const index = parseBuildingModel(model);
      const scene = buildScene(index);
      const d = scene.byElement.get(main.id)![0];
      const covering = vertices(d.geometry, d.materials.indexOf(main.material_id!)).map((v) =>
        v.applyMatrix4(d.matrix),
      );
      const top = Math.max(...covering.map((v) => v.z));
      const bottom = Math.min(...covering.map((v) => v.z));
      expect(top - bottom).toBeGreaterThan(0.5);
      const highest = covering.filter((v) => v.z > top - 1e-6);
      const lowest = covering.filter((v) => v.z < bottom + 1e-6);
      const coord = (v: Vector3) => (high === "N" || high === "S" ? v.y : v.x);
      const sign = high === "N" || high === "E" ? 1 : -1;
      // Every high vertex is on the high side of every low vertex.
      for (const h of highest)
        for (const l of lowest) expect(sign * (coord(h) - coord(l))).toBeGreaterThan(1);
      const enc = roofEnclosure(main, index)!;
      const infill = vertices(d.geometry, d.materials.indexOf(enc.outer)).map((v) =>
        v.applyMatrix4(d.matrix),
      );
      expect(infill.length).toBeGreaterThan(0);
      expect(Math.max(...infill.map((v) => v.z))).toBeLessThan(top);
    },
  );
});

describe("hip roofs with a gable end (1.6.0)", () => {
  it("runs the ridge to the gable end and hips only the other end", () => {
    const model = generatedTModelJson();
    const roof = model.elements.find(
      (e) =>
        e.type === "roof" && e.properties.roof_type === "gable" && e.properties.ridge_axis === "x",
    );
    if (roof?.type !== "roof") throw new Error("fixture has no gable roof along x");
    roof.properties = { ...roof.properties, roof_type: "hip", gable_end: "E" };
    const index = parseBuildingModel(model);
    const d = buildScene(index).byElement.get(roof.id)![0];
    const covering = vertices(d.geometry, d.materials.indexOf(roof.material_id!));
    const xs = roof.properties.outline.map((p) => p.x);
    const ys = roof.properties.outline.map((p) => p.y);
    const [minX, maxX] = [Math.min(...xs), Math.max(...xs)];
    const depth = Math.max(...ys) - Math.min(...ys);
    const ridgeZ = Math.max(...covering.map((v) => v.z));
    const ridge = covering.filter((v) => Math.abs(v.z - ridgeZ) < 1e-6).map((v) => v.x);
    // (Mesh vertices are in the roof's own frame.) Hipped at the west: the ridge starts half
    // the depth in; a gable at the east: it reaches it.
    expect(Math.min(...ridge)).toBeCloseTo(minX + depth / 2, 5);
    expect(Math.max(...ridge)).toBeCloseTo(maxX, 5);
    // The gable end is closed by a trim triangle.
    const trim = vertices(d.geometry, d.materials.indexOf(ROOF_TRIM));
    expect(trim.some((v) => Math.abs(v.x - maxX) < 1e-6 && v.z > ridgeZ - 1e-3)).toBe(true);
  });
});

/** Area of a triangle list seen from above. */
function planArea(tris: Vector3[]): number {
  let area = 0;
  for (let i = 0; i < tris.length; i += 3) {
    const [a, b, c] = [tris[i], tris[i + 1], tris[i + 2]];
    area += Math.abs((b.x - a.x) * (c.y - a.y) - (c.x - a.x) * (b.y - a.y)) / 2;
  }
  return area;
}

describe("roofs opened for dormers and low eaves (1.7.0)", () => {
  const model = generatedShellModelJson();
  const index = parseBuildingModel(model);
  const scene = buildScene(index);
  const roofOf = (key: string) => {
    const el = bySemanticKey(model, key);
    if (el.type !== "roof") throw new Error(`${key} is not a roof`);
    return { roof: el, mesh: scene.byElement.get(el.id)![0] };
  };

  it("leaves the covering out exactly where the notches are", () => {
    const { roof, mesh } = roofOf("roof:shell:main");
    const notches = roof.properties.notches ?? [];
    expect(notches).toHaveLength(4);
    const xs = roof.properties.outline.map((p) => p.x);
    const ys = roof.properties.outline.map((p) => p.y);
    const whole = (Math.max(...xs) - Math.min(...xs)) * (Math.max(...ys) - Math.min(...ys));
    const open = notches.reduce((sum, n) => sum + (n.x1 - n.x0) * (n.y1 - n.y0), 0);
    const covering = vertices(mesh.geometry, mesh.materials.indexOf(roof.material_id!));
    expect(planArea(covering)).toBeCloseTo(whole - open, 3);
    for (let i = 0; i < covering.length; i += 3) {
      const mid = covering[i]
        .clone()
        .add(covering[i + 1])
        .add(covering[i + 2])
        .divideScalar(3);
      expect(
        notches.some((n) => mid.x > n.x0 && mid.x < n.x1 && mid.y > n.y0 && mid.y < n.y1),
      ).toBe(false);
    }
  });

  it("starts the gable infill above the high gable wall, never over its windows", () => {
    const { roof, mesh } = roofOf("roof:shell:main");
    const enc = roofEnclosure(roof, index)!;
    const infill = vertices(mesh.geometry, mesh.materials.indexOf(enc.outer));
    const walls = model.elements.filter(
      (e) => e.type === "wall" && e.semantic_key.startsWith("wall:shell:L1:main:west"),
    );
    const high = walls.find((w) => w.type === "wall" && w.dimensions.height > 2)!;
    if (high.type !== "wall") throw new Error("no high gable wall");
    const top = high.dimensions.height - roof.position.z; // both on the same level
    const y = [high.position.y, high.position.y - high.dimensions.length].map(
      (v) => v - roof.position.y,
    );
    const [lo, hi] = [Math.min(...y), Math.max(...y)];
    for (let i = 0; i < infill.length; i += 3) {
      const mid = infill[i]
        .clone()
        .add(infill[i + 1])
        .add(infill[i + 2])
        .divideScalar(3);
      if (mid.y > lo && mid.y < hi) expect(mid.z).toBeGreaterThan(top);
    }
    expect(infill.length).toBeGreaterThan(0);
  });

  it("closes the sides of a dormer down to the main roof", () => {
    for (const key of ["roof:gable:main:south", "roof:gable:main:south:2"]) {
      const { roof, mesh } = roofOf(key);
      const cheeks = roof.properties.cheeks!;
      const outer = roofEnclosure(roof, index)!.outer;
      const side = vertices(mesh.geometry, mesh.materials.indexOf(outer));
      const o = roof.dimensions.overhang;
      const eaves = o * Math.tan((roof.properties.pitch_deg * Math.PI) / 180);
      const top = eaves - roof.dimensions.thickness;
      expect(Math.min(...side.map((v) => v.z))).toBeCloseTo(top - cheeks.height, 5);
      const low = side.filter((v) => v.z < top - 0.01);
      expect(low.every((v) => Math.abs(v.y - o) < 1e-6)).toBe(true); // at its front wall
    }
  });

  it("returns a plane without notches unchanged", () => {
    const plane = [new Vector3(0, 0, 0), new Vector3(4, 0, 0), new Vector3(2, 2, 1)];
    expect(openPolygon(plane, [])).toEqual([plane]);
  });
});

describe("exposed wall ends", () => {
  it("finishes the ends of an exterior wall like its outside face", () => {
    // The front wall of a dormer stands free of its neighbours: both ends are visible.
    const model = generatedShellModelJson();
    const scene = buildScene(parseBuildingModel(model));
    const wall = bySemanticKey(model, "wall:shell:L1:main:south:4");
    if (wall.type !== "wall") throw new Error("not a wall");
    const d = scene.byElement.get(wall.id)![0];
    const outer = d.materials.findIndex((m) => m.startsWith(wall.properties.finish_right_id!));
    const ends = vertices(d.geometry, outer).map((v) => [v.x, v.y]);
    const t = wall.dimensions.thickness / 2;
    for (const x of [0, wall.dimensions.length])
      expect(ends.some(([a, b]) => Math.abs(a - x) < 1e-6 && Math.abs(b - t) < 1e-6)).toBe(true);
  });
});
