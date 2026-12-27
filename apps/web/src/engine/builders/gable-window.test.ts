import { Box3, Vector3 } from "three";
import { describe, expect, it } from "vitest";

import { parseBuildingModel } from "../model/parse";
import type { BuildingModel, Layer, Roof, Window } from "../model/types";
import { buildScene, elementBounds } from "../scene/build-scene";
import { elementVisibility } from "../scene/visibility";
import { generatedTModelJson } from "../test-fixtures";
import { roofEnclosure } from "./roof";

const isGable = (e: BuildingModel["elements"][number]): e is Roof =>
  e.type === "roof" && e.properties.roof_type === "gable";

/** The T house with a window in the middle of one end of a gable roof. */
function withWindow(end: "first" | "second") {
  const json = structuredClone(generatedTModelJson());
  const roof = json.elements.find(isGable)!;
  const source = json.elements.find((e): e is Window => e.type === "window")!;
  const ys = roof.properties.outline.map((p) => p.y);
  const xs = roof.properties.outline.map((p) => p.x);
  const alongX = roof.properties.ridge_axis === "x";
  const span = alongX ? Math.max(...ys) - Math.min(...ys) : Math.max(...xs) - Math.min(...xs);
  const ends = alongX ? (["W", "E"] as const) : (["S", "N"] as const);
  const slope = Math.tan((roof.properties.pitch_deg * Math.PI) / 180);
  const low = roof.dimensions.overhang * slope;
  // Left of the middle, so a mirrored offset would show.
  const width = 0.4;
  const x = span / 2 - 0.6;
  const height = x * slope - roof.dimensions.thickness - low - 0.05;
  const win: Window = {
    ...source,
    id: "00000000-0000-4000-8000-00000000abcd",
    semantic_key: "window:test:gable",
    level_id: roof.level_id,
    position: { x, y: 0, z: low },
    relationships: [{ kind: "hosted_by", target_id: roof.id }],
    dimensions: { width, height },
    properties: { ...source.properties, gable_end: ends[end === "first" ? 0 : 1], mullions: 0 },
  };
  json.elements.push(win);
  return { index: parseBuildingModel(json), roof, win };
}

describe("windows in a gable (1.7.0)", () => {
  it.each(["first", "second"] as const)("leave the end wall open on the %s end", (end) => {
    const { index, roof, win } = withWindow(end);
    const scene = buildScene(index);
    const glass = scene.byElement.get(win.id)!.find((d) => d.part === "glass")!;
    glass.geometry.computeBoundingBox();
    const pane = glass.geometry.boundingBox!.clone().applyMatrix4(glass.matrix);
    const middle = pane.getCenter(new Vector3());

    // No piece of the end wall crosses the middle of the glass.
    const d = scene.byElement.get(roof.id)![0];
    const pos = d.geometry.getAttribute("position");
    const outer = d.materials.indexOf(roofEnclosure(roof, index)!.outer);
    const group = d.geometry.groups[outer];
    const thickness = 0.4;
    let near = 0;
    for (let i = group.start; i < group.start + group.count; i += 3) {
      const face = new Box3();
      for (let k = 0; k < 3; k++)
        face.expandByPoint(new Vector3().fromBufferAttribute(pos, i + k).applyMatrix4(d.matrix));
      if (face.distanceToPoint(middle) < thickness) near += 1;
      const size = face.getSize(new Vector3());
      const flat = size.x < size.y ? "x" : "y";
      if (size[flat] > 1e-3) continue; // a slope or a return, not the end wall
      const at = middle.clone();
      at[flat] = face.min[flat];
      const same = Math.abs(middle[flat] - at[flat]) < thickness;
      expect(same && face.containsPoint(at)).toBe(false);
    }
    expect(near).toBeGreaterThan(0); // the end wall is there, around the window
    expect(elementBounds(scene, roof.id)!.containsBox(elementBounds(scene, win.id)!)).toBe(true);
  });

  it("disappear with their roof", () => {
    const { index, win } = withWindow("first");
    const state = {
      levelFilter: "all" as const,
      layers: new Proxy({} as Record<Layer, boolean>, { get: () => true }),
      showRoof: true,
      showExteriorWalls: true,
    };
    expect(elementVisibility(win, index, state)).toBe("visible");
    expect(elementVisibility(win, index, { ...state, showRoof: false })).toBe("hidden");
  });
});
