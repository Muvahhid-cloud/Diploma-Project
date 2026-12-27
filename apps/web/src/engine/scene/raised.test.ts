import { Box3, Vector3 } from "three";
import { describe, expect, it } from "vitest";

import { wallPanels } from "../builders/wall-layout";
import { buildPlanDrawing } from "../drawing/plan";
import { parseBuildingModel } from "../model/parse";
import { demoModelJson } from "../test-fixtures";
import { buildScene } from "./build-scene";
import { groundDepth, planSite } from "./site";

type Json = Record<string, unknown> & {
  levels: { id: string }[];
  elements: (Record<string, unknown> & {
    id: string;
    type: string;
    properties: Record<string, unknown>;
  })[];
};

const UP = 1.4;
const STAIR = "00000000-0000-4000-8000-0000000000aa";

/** The demo house 1.4 m above the ground, with a stair on its street side. */
function raised() {
  const json = demoModelJson() as unknown as Json;
  const level = json.levels[0].id;
  const slab = json.elements.find((e) => e.type === "slab" && e.properties.slab_kind === "ground")!;
  slab.properties.base = { height: UP, material_id: "concrete", color: "#82b1bb" };
  const flight = json.elements.find((e) => e.type === "stair")!;
  const scene = buildScene(parseBuildingModel(demoModelJson()));
  const door = planSite(scene.index, scene.bounds).strips.find((s) => s.kind === "path")!;
  const [x, y] = door.points[0];
  json.elements.push({
    ...structuredClone(flight),
    id: STAIR,
    semantic_key: "stair:outside:front",
    name: "Outside stair",
    level_id: level,
    position: { x: x + 0.8, y: y - 2 - 1.96, z: -UP },
    rotation: { x: 0, y: 0, z: Math.PI / 2 },
    relationships: [],
    dimensions: { width: 1.6, run_length: 1.96, rise_total: UP, landing_depth: null },
    properties: {
      stair_type: "straight",
      risers: 8,
      riser_height: UP / 8,
      tread_depth: 0.28,
      from_level_id: level,
      to_level_id: level,
      outside: true,
    },
  });
  return { model: parseBuildingModel(json), door: door.points[0], slab: slab.id, level };
}

describe("a raised house (schema 1.7.0)", () => {
  it("stands on a base down to the ground, and the ground is that much lower", () => {
    const { model, slab } = raised();
    const scene = buildScene(model);
    expect(groundDepth(scene.index)).toBe(UP);
    const box = new Box3();
    for (const d of scene.byElement.get(slab)!) {
      d.geometry.computeBoundingBox();
      box.union(d.geometry.boundingBox!.clone().applyMatrix4(d.matrix));
    }
    expect(box.min.z).toBeCloseTo(-UP);
    expect(box.max.z).toBeCloseTo(0);
  });

  it("a house on the ground has no depth", () => {
    expect(groundDepth(buildScene(parseBuildingModel(demoModelJson())).index)).toBe(0);
  });

  it("the outside stair climbs from the ground to one riser below the deck", () => {
    const box = new Box3();
    for (const d of buildScene(raised().model).byElement.get(STAIR)!) {
      d.geometry.computeBoundingBox();
      box.union(d.geometry.boundingBox!.clone().applyMatrix4(d.matrix));
    }
    const size = box.getSize(new Vector3());
    expect(box.min.z).toBeCloseTo(-UP);
    expect(box.max.z).toBeCloseTo(-UP / 8);
    expect([size.x, size.y]).toEqual([expect.closeTo(1.6), expect.closeTo(1.96)]);
  });

  it("the path starts at the stair's foot and nothing grows on the stair", () => {
    const { model, door } = raised();
    const scene = buildScene(model);
    const plan = planSite(scene.index, scene.bounds);
    const path = plan.strips.find((s) => s.kind === "path")!;
    expect(path.points[0][0]).toBeCloseTo(door[0]);
    expect(path.points[0][1]).toBeCloseTo(door[1] - 3.96);
    expect(plan.streetY).toBeLessThan(path.points[0][1] - 1);
    const onStair = plan.plants.filter(
      (p) => Math.abs(p.x - door[0]) < 0.9 && p.y < door[1] && p.y > door[1] - 3.96,
    );
    expect(onStair).toEqual([]);
  });

  it("the outside stair is drawn once, on the ground floor plan", () => {
    const { model, level } = raised();
    const scene = buildScene(model);
    const drawn = buildPlanDrawing(scene.index, level).groups.filter((g) => g.elementId === STAIR);
    expect(drawn).toHaveLength(1);
  });
});

describe("openings above one another in a wall", () => {
  it("a window over a sunken garage's door keeps the wall around both", () => {
    const door = { u0: 0.5, u1: 3, z0: 0, z1: 2.2 };
    const window = { u0: 1, u1: 2.4, z0: 2.8, z1: 4 };
    const panels = wallPanels(0, 4, 4.3, [door, window]);
    const area = panels.reduce((a, p) => a + (p.u1 - p.u0) * (p.z1 - p.z0), 0);
    expect(area).toBeCloseTo(4 * 4.3 - 2.5 * 2.2 - 1.4 * 1.2);
    for (const o of [door, window])
      for (const p of panels) {
        const w = Math.min(o.u1, p.u1) - Math.max(o.u0, p.u0);
        const h = Math.min(o.z1, p.z1) - Math.max(o.z0, p.z0);
        expect(Math.min(w, h)).toBeLessThan(1e-6);
      }
  });
});
