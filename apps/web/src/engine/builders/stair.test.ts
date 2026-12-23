import { Vector3 } from "three";
import { describe, expect, it } from "vitest";

import { stairItems } from "../drawing/symbols";
import { parseBuildingModel } from "../model/parse";
import type { Stair } from "../model/types";
import { buildScene, elementBounds } from "../scene/build-scene";
import { bySemanticKey, demoModelJson } from "../test-fixtures";
import { flightRisers } from "./stair";

/** The demo house's straight flight turned into a half turn (schema 1.5.0). */
function halfTurnDemo() {
  const json = demoModelJson();
  const stair = json.elements.find((e) => e.semantic_key === "stair:main") as Stair;
  const t = stair.properties.tread_depth;
  const n1 = Math.ceil(stair.properties.risers / 2);
  const landing = 1.1;
  Object.assign(stair, {
    properties: { ...stair.properties, stair_type: "half_turn" },
    dimensions: { ...stair.dimensions, landing_depth: landing, run_length: (n1 - 1) * t + landing },
  });
  return { index: parseBuildingModel(json), stair };
}

describe("half-turn stair", () => {
  it("splits the risers over two flights", () => {
    const { stair } = halfTurnDemo();
    expect(flightRisers(stair)).toEqual([8, 8]);
  });

  it("builds both flights and the landing inside run_length x 2 width, up to the next floor", () => {
    const { index, stair } = halfTurnDemo();
    const scene = buildScene(index);
    const b = elementBounds(scene, bySemanticKey(index.model, "stair:main").id)!;
    const s = b.getSize(new Vector3());
    // The demo flight runs along +y (rotated): run along y, the two flights side by side in x.
    expect(s.y).toBeCloseTo(stair.dimensions.run_length, 2);
    expect(s.x).toBeCloseTo(2 * stair.dimensions.width, 2);
    const { risers, riser_height: r } = stair.properties;
    expect(b.max.z).toBeCloseTo(risers * r, 3); // risers stored to 1 mm
    for (const d of scene.descriptors) {
      const pos = d.geometry.getAttribute("position");
      expect(Array.from(pos.array as Float32Array).every(Number.isFinite), d.key).toBe(true);
    }
  });

  it("draws treads of both flights and a walking line in plan", () => {
    const { stair } = halfTurnDemo();
    const lower = stairItems(stair, false);
    const upper = stairItems(stair, true);
    // outline + landing edge + middle line + 2 x 6 treads + 3 walking-line segments + arrow + dot
    expect(lower.length).toBe(3 + 12 + 3 + 2);
    expect(upper.length).toBe(lower.length);
  });
});
