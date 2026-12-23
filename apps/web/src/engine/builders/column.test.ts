import { Vector3 } from "three";
import { describe, expect, it } from "vitest";

import type { Column } from "../model/types";
import { parseBuildingModel } from "../model/parse";
import { buildScene, elementBounds } from "../scene/build-scene";
import { demoModelJson } from "../test-fixtures";

/** The demo house with one post added on the ground floor (schema 1.4.0). */
function withColumn(shape: "square" | "round"): {
  model: ReturnType<typeof demoModelJson>;
  id: string;
} {
  const model = demoModelJson();
  const level = model.levels[0];
  const id = "7d0c2a52-0c8e-4b52-9a0b-6f1b8a3c0001";
  const column: Column = {
    id,
    type: "column",
    name: "Post 1",
    layer: "structure",
    level_id: level.id,
    position: { x: -2, y: -2, z: 0 },
    rotation: { x: 0, y: 0, z: 0 },
    material_id: "wood",
    relationships: [],
    origin: "user",
    locked: false,
    semantic_key: "column:test",
    type_ref: null,
    dimensions: { width: 0.2, depth: 0.2, height: 2.7 },
    properties: { shape },
  };
  model.elements.push(column as never);
  return { model, id };
}

describe("column builder", () => {
  it.each(["square", "round"] as const)(
    "builds a %s post at its size, standing on its level",
    (shape) => {
      const { model, id } = withColumn(shape);
      const scene = buildScene(parseBuildingModel(model));
      const size = elementBounds(scene, id)!.getSize(new Vector3());
      expect(size.x).toBeCloseTo(0.2, 3);
      expect(size.y).toBeCloseTo(0.2, 3);
      expect(size.z).toBeCloseTo(2.7, 3);
      expect(elementBounds(scene, id)!.min.z).toBeCloseTo(0, 3);
    },
  );
});

describe("chimney builder", () => {
  it("builds the stack and a cap that overhangs it", () => {
    const model = demoModelJson();
    const id = "7d0c2a52-0c8e-4b52-9a0b-6f1b8a3c0002";
    model.elements.push({
      id,
      type: "chimney",
      name: "Chimney",
      layer: "architecture",
      level_id: model.levels[0].id,
      position: { x: -3, y: -3, z: 0 },
      rotation: { x: 0, y: 0, z: 0 },
      material_id: "brick",
      relationships: [],
      origin: "user",
      locked: false,
      semantic_key: "chimney:test",
      type_ref: null,
      dimensions: { width: 0.6, depth: 0.5, height: 9 },
      properties: { finish_color: "#d8d2c8" },
    } as never);
    const scene = buildScene(parseBuildingModel(model));
    const size = elementBounds(scene, id)!.getSize(new Vector3());
    expect(size.x).toBeCloseTo(0.72, 3);
    expect(size.y).toBeCloseTo(0.62, 3);
    expect(size.z).toBeCloseTo(9, 3);
  });
});
