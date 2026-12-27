import { describe, expect, it } from "vitest";

import { type EditableReading, parseReading, setStoreys, volumesOf } from "./marks-edit";
import {
  addPart,
  canRemove,
  isPlaced,
  measureAgain,
  movePart,
  partProblems,
  partsOf,
  removePart,
  resizePart,
  sizePart,
} from "./parts-edit";

const volume = (key: string, x_m: number, width_m: number, depth_m: number, more = {}) => ({
  key,
  x_m,
  y_m: 0,
  width_m,
  depth_m,
  storeys: 1,
  base_storey: 0,
  garage: false,
  roof: { type: "hip", ridge: null, covering: "tiles_red" },
  ...more,
});
const box = (name: string, x0: number, x1: number) => ({
  volume: name,
  x0,
  x1,
  eaves_y: 0.5,
  top_y: 0.4,
});

function read(): EditableReading {
  const reading = parseReading({
    sheet: {
      building: {
        shell: {
          volumes: [
            volume("main", 0, 10, 9, { storeys: 2 }),
            volume("garage", 10, 4, 6, { garage: true }),
            volume("wing", -3, 3, 5),
          ],
          faces: [
            { volume: "main", skin: "brick" },
            { volume: "garage", skin: "stone" },
            { volume: null, skin: "white_plaster" },
          ],
          chimneys: [{ volume: "garage", facade: "rear" }],
          entrance: "main",
        },
        shell_evidence: [
          { part: "/volumes/0", basis: "seen" },
          { part: "/volumes/1/roof", basis: "guessed" },
          { part: "/volumes/2", basis: "estimated" },
        ],
      },
    },
    marks: {
      views: [
        {
          facade: "front",
          ground_y: 0.8,
          boxes: [box("main", 0.1, 0.6), box("garage", 0.6, 0.8)],
          gables: [],
          openings: [{ kind: "window", volume: "garage", x0: 0.65, y0: 0.6, x1: 0.7, y1: 0.7 }],
        },
      ],
      angled: [],
    },
  });
  if (!reading) throw new Error("fixture");
  return reading;
}
/** The house as measured: a little wider than the AI read it. */
const BUILT = new Map([
  ["main", { x_m: 0, y_m: 0, width_m: 11, depth_m: 9 }],
  ["garage", { x_m: 11, y_m: 0, width_m: 4.4, depth_m: 6 }],
  ["wing", { x_m: -3.3, y_m: 0, width_m: 3.3, depth_m: 5 }],
]);
const part = (r: EditableReading, key: string) => {
  const found = partsOf(r, BUILT).find((p) => p.key === key);
  if (!found) throw new Error(key);
  return found;
};

describe("the parts of the house on its plan", () => {
  it("starts from the measured sizes and keeps them once a part was moved", () => {
    expect(isPlaced(read())).toBe(false);
    const after = movePart(read(), BUILT, "garage", 0, 2);
    expect(isPlaced(after)).toBe(true);
    expect(volumesOf(after)[0]).toMatchObject({ width_m: 11 });
    expect(part(after, "garage")).toMatchObject({ x_m: 11, y_m: 2, width_m: 4.4 });
  });

  it("joins walls that come close and never leaves a part inside another", () => {
    expect(part(movePart(read(), BUILT, "garage", 0.3, 0.2), "garage")).toMatchObject({
      x_m: 11,
      y_m: 0,
    });
    const inside = movePart(read(), BUILT, "wing", 1, 0);
    expect(part(inside, "wing").x_m).toBe(-3.3);
    expect(partProblems(partsOf(inside, BUILT))).toEqual([]);
  });

  it("lets a one-storey garage go under the house", () => {
    const under = movePart(read(), BUILT, "garage", -2, -2);
    expect(part(under, "garage")).toMatchObject({ x_m: 9, y_m: -2 });
    expect(partProblems(partsOf(under, BUILT))).toEqual([]);
    expect(partProblems(partsOf(setStoreys(under, "garage", 2), BUILT))).toContainEqual({
      key: "garage",
      why: "inside",
    });
  });

  it("resizes from a corner, within limits", () => {
    const r = resizePart(read(), BUILT, "garage", "back right", 17, 7);
    expect(part(r, "garage")).toMatchObject({ x_m: 11, width_m: 6, depth_m: 7 });
    const before = read();
    expect(resizePart(before, BUILT, "garage", "back right", 11.2, 7)).toBe(before);
  });

  it("moves the parts beside a part that gets wider", () => {
    const r = sizePart(read(), BUILT, "main", { width_m: 13 });
    expect(part(r, "main").width_m).toBe(13);
    expect(part(r, "garage").x_m).toBe(13);
    expect(part(r, "wing").x_m).toBe(-3.3);
  });

  it("removes a part with everything on it and renumbers what is known of the others", () => {
    const r = removePart(read(), BUILT, "garage");
    const { shell, shell_evidence } = r.sheet.building;
    expect(shell.volumes.map((v) => v.key)).toEqual(["main", "wing"]);
    expect(shell.faces).toEqual([
      { volume: "main", skin: "brick" },
      { volume: null, skin: "white_plaster" },
    ]);
    expect(shell.chimneys).toEqual([]);
    expect(shell_evidence?.map((e) => e.part)).toEqual(["/volumes/0", "/volumes/1"]);
    expect(r.marks?.views[0]?.boxes.map((b) => b.volume)).toEqual(["main"]);
    expect(r.marks?.views[0]?.openings[0]?.volume).toBeNull();
  });

  it("keeps the last part with rooms on the ground", () => {
    const only = removePart(read(), BUILT, "wing");
    expect(canRemove(only, "main")).toBe(false);
    expect(removePart(only, BUILT, "main")).toBe(only);
    expect(canRemove(only, "garage")).toBe(true);
  });

  it("adds a garage where the house has a free side, in its materials", () => {
    const added = addPart(removePart(read(), BUILT, "garage"), BUILT, "garage");
    if (!added) throw new Error("no room");
    expect(added.key).toBe("garage");
    expect(part(added.reading, "garage")).toMatchObject({
      x_m: 11,
      garage: true,
      storeys: 1,
      roof: { type: "hip", covering: "tiles_red" },
    });
    expect(added.reading.sheet.building.shell.faces).toContainEqual({
      volume: "garage",
      skin: "brick",
    });
    // Both street sides taken: behind the house, under a key of its own.
    const second = addPart(read(), BUILT, "garage");
    expect(second?.key).toBe("garage_2");
    expect(second && part(second.reading, "garage_2").y_m).toBe(9);
    expect(second && partProblems(partsOf(second.reading, BUILT))).toEqual([]);
  });

  it("puts a room on top of a low part", () => {
    const added = addPart(read(), BUILT, "upper");
    expect(added && part(added.reading, "upper")).toMatchObject({
      x_m: 11,
      width_m: 4.4,
      base_storey: 1,
    });
    expect(added && partProblems(partsOf(added.reading, BUILT))).toEqual([]);
    // Without the part below, the room hangs in the air.
    const gone = added && removePart(added.reading, BUILT, "garage");
    expect(gone && partProblems(partsOf(gone, BUILT))).toContainEqual({
      key: "upper",
      why: "floating",
    });
  });

  it("puts the first room upstairs over the main house, where a stair fits", () => {
    const low = addPart(setStoreys(read(), "main", 1), BUILT, "upper");
    expect(low && part(low.reading, "upper")).toMatchObject({ x_m: 0, width_m: 7, base_storey: 1 });
  });

  it("says which part stands loose", () => {
    const r = movePart(read(), BUILT, "garage", 5, 0);
    expect(partProblems(partsOf(r, BUILT))).toEqual([{ key: "garage", why: "loose" }]);
  });

  it("goes back to measuring on the photo", () => {
    const first = read();
    const r = measureAgain(sizePart(first, BUILT, "main", { width_m: 20 }), first);
    expect(isPlaced(r)).toBe(false);
    expect(volumesOf(r)[0]?.width_m).toBe(10);
    expect(part(r, "main").width_m).toBe(11);
  });
});
