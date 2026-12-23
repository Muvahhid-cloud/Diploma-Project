import { type BufferGeometry, Vector3 } from "three";
import { describe, expect, it } from "vitest";

import { parseBuildingModel } from "../model/parse";
import type { Roof } from "../model/types";
import { buildScene } from "../scene/build-scene";
import { generatedModelJson, generatedTModelJson } from "../test-fixtures";
import { gableCladding, roofEnclosure } from "./roof";

/** Facade details (spec 1.5.0, docs/3d-engine.md §16.24): plinth band and gable cladding. */

interface RawElement {
  id: string;
  type: string;
  semantic_key?: string;
  properties: Record<string, unknown>;
}

function elementsOf(json: unknown): RawElement[] {
  return (json as { elements: RawElement[] }).elements;
}

function vertices(geometry: BufferGeometry, group: number): Vector3[] {
  const pos = geometry.getAttribute("position");
  const g = geometry.groups[group];
  const out: Vector3[] = [];
  for (let i = g.start; i < g.start + g.count; i++)
    out.push(new Vector3().fromBufferAttribute(pos, i));
  return out;
}

describe("plinth band (1.5.0)", () => {
  it("draws the outer face below the plinth height in the band's material", () => {
    const json = structuredClone(generatedModelJson());
    const wall = elementsOf(json).find(
      (e) => e.type === "wall" && e.semantic_key === "wall:ext:L0:S",
    )!;
    wall.properties.plinth_height = 0.6;
    wall.properties.plinth_material_id = "cladding_stone";
    const index = parseBuildingModel(json);
    const d = buildScene(index).byElement.get(wall.id)![0];
    const band = d.materials.indexOf("cladding_stone");
    expect(band).toBeGreaterThanOrEqual(0);
    const zs = vertices(d.geometry, band).map((v) => v.z);
    expect(Math.min(...zs)).toBeCloseTo(0, 6);
    expect(Math.max(...zs)).toBeCloseTo(0.6, 6);
  });

  it("leaves walls without a plinth exactly as before", () => {
    const index = parseBuildingModel(generatedModelJson());
    const scene = buildScene(index);
    for (const [, descriptors] of scene.byElement)
      for (const d of descriptors) expect(d.materials).not.toContain("cladding_stone");
  });
});

describe("gable cladding (1.5.0)", () => {
  it("clads the gable ends of a roof in the requested material", () => {
    const json = structuredClone(generatedTModelJson());
    const gable = elementsOf(json).find(
      (e) => e.type === "roof" && e.properties.roof_type === "gable",
    )!;
    gable.properties.gable_material_id = "cladding_timber";
    const index = parseBuildingModel(json);
    const roof = index.elementsById.get(gable.id) as Roof;
    const d = buildScene(index).byElement.get(roof.id)![0];
    expect(d.materials).toContain("cladding_timber");
    // The cladding replaces the facade finish on the outside of the gable ends.
    expect(d.materials).not.toContain(roofEnclosure(roof, index)!.outer);
  });

  it("gives a roof on posts thin clad gable ends only when asked", () => {
    const index = parseBuildingModel(generatedTModelJson());
    const roof = [...index.elementsById.values()].find((e) => e.type === "roof") as Roof;
    expect(gableCladding({ ...roof, properties: { ...roof.properties } }, null)).toBeNull();
    const clad = gableCladding(
      { ...roof, properties: { ...roof.properties, gable_material_id: "cladding_timber" } },
      null,
    )!;
    expect(clad.outer).toBe("cladding_timber");
    expect(clad.thickness).toBeLessThan(0.1);
  });
});
