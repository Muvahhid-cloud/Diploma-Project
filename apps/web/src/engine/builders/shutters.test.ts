import { describe, expect, it } from "vitest";

import { indexModel } from "../model/model-index";
import { parseBuildingModel } from "../model/parse";
import type { Window } from "../model/types";
import { buildScene, elementBounds } from "../scene/build-scene";
import { bySemanticKey, demoModelJson } from "../test-fixtures";
import { shutterWidth } from "./shutters";

const at = (id: string, x: number, width: number, color: string | null = "#223344") =>
  ({
    id,
    type: "window",
    position: { x, y: 0, z: 0.9 },
    dimensions: { width, height: 1.4 },
    properties: { shutter_color: color },
  }) as unknown as Window;

describe("shutters", () => {
  // The same cases as tests/building/test_shutters.py: both sides follow one rule.
  it("cover half the window, less where the wall is short", () => {
    const w = at("a", 2, 1);
    expect(shutterWidth(w, [w], 6)).toBe(0.5);
    expect(shutterWidth(w, [w], 3.3)).toBe(0.27);
    expect(shutterWidth(w, [w], 3.1)).toBeNull();
    expect(shutterWidth(at("a", 2, 1, null), [], 6)).toBeNull();
  });

  it("share the wall with a neighbour's shutters", () => {
    const w = at("a", 2, 1);
    expect(shutterWidth(w, [w, at("b", 3.7, 1)], 8)).toBe(0.32);
    expect(shutterWidth(w, [w, at("b", 3.4, 1, null)], 8)).toBe(0.37);
  });

  it("are drawn beside the window on the outside only", () => {
    const json = structuredClone(demoModelJson()) as unknown as {
      elements: { semantic_key: string; properties: Record<string, unknown> }[];
    };
    const key = "window:kitchen_s";
    const plain = parseBuildingModel(json).model;
    json.elements.find((e) => e.semantic_key === key)!.properties.shutter_color = "#223344";
    const { model } = parseBuildingModel(json);
    const id = bySemanticKey(model, key).id;
    const [a, b] = [plain, model].map((m) => elementBounds(buildScene(indexModel(m)), id)!);
    expect(b.min.x).toBeLessThan(a.min.x - 0.15);
    expect(b.max.x).toBeGreaterThan(a.max.x + 0.15);
    expect(b.max.y).toBeCloseTo(a.max.y, 3); // the inside is unchanged (outside = -y here)
  });
});
