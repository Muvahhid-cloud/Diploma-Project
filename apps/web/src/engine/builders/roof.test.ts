import { type BufferGeometry, Vector3 } from "three";
import { describe, expect, it } from "vitest";

import { parseBuildingModel } from "../model/parse";
import { buildScene } from "../scene/build-scene";
import { generatedModelJson, generatedTModelJson } from "../test-fixtures";
import { ROOF_TRIM, roofEnclosure } from "./roof";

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
