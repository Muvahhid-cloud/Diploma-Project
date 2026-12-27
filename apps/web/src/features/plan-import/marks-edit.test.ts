import { describe, expect, it } from "vitest";

import {
  addWall,
  addWindow,
  type EditableReading,
  hasShutters,
  moveHandle,
  moveOpening,
  parseReading,
  removeShape,
  roofChoice,
  setRoof,
  setShutters,
  setStoreys,
  setWallOf,
  type Shape,
  shapesOf,
  volumesOf,
} from "./marks-edit";

const window = { kind: "window", x0: 0.4, y0: 0.4, x1: 0.45, y1: 0.5 };
const RAW = {
  plans: [],
  sheet: {
    views: [],
    building: {
      storeys: 2,
      shell: {
        volumes: [
          {
            key: "main",
            x_m: 0,
            y_m: 0,
            width_m: 10,
            depth_m: 9,
            storeys: 2,
            roof: { type: "gable", ridge: "along_street", pitch_deg: 35, high_side: null },
          },
          {
            key: "garage",
            x_m: 10,
            y_m: 0,
            width_m: 4,
            depth_m: 6,
            storeys: 1,
            garage: true,
            roof: { type: "flat" },
          },
        ],
        chimneys: [{ volume: "main" }],
      },
    },
  },
  marks: {
    views: [
      {
        facade: "front",
        straight: true,
        ground_y: 0.8,
        boxes: [{ volume: "main", x0: 0.1, x1: 0.3, eaves_y: 0.5, top_y: 0.4 }],
        gables: [],
        openings: [window],
        porch: null,
      },
    ],
    angled: [
      {
        walls: [
          {
            volume: "main",
            facade: "left",
            left_x: 0.5,
            left_top_y: 0.4,
            left_bottom_y: 0.7,
            right_x: 0.7,
            right_top_y: 0.3,
            right_bottom_y: 0.8,
            openings: [window],
          },
        ],
      },
    ],
  },
};

const read = (): EditableReading => {
  const reading = parseReading(RAW);
  if (!reading) throw new Error("fixture");
  return reading;
};
const shape = (r: EditableReading, id: string): Shape => {
  const found = shapesOf(r).find((s) => s.id === id);
  if (!found) throw new Error(id);
  return found;
};
const handle = (s: Shape, label: string) => {
  const found = s.handles.find((h) => h.label.endsWith(label));
  if (!found) throw new Error(label);
  return found;
};
const WALL = "marks.angled.0.walls.0";
const BOX = "marks.views.0.boxes.0";

describe("correcting the marks on a photo", () => {
  it("keeps everything of the reading it does not edit", () => {
    expect(read()).toMatchObject(RAW);
    expect(parseReading({ sheet: { building: { shell: null } } })).toBeNull();
    expect(parseReading(null)).toBeNull();
  });

  it("moves one corner of a wall and marks the wall as checked", () => {
    const before = read();
    const s = shape(before, WALL);
    const after = moveHandle(before, s, handle(s, "top left corner"), 0.52, 0.42);
    const wall = after.marks?.angled[0]?.walls[0];
    expect(wall).toMatchObject({
      left_x: 0.52,
      left_top_y: 0.42,
      left_bottom_y: 0.7,
      checked: true,
    });
    expect(before.marks?.angled[0]?.walls[0]?.checked).toBeUndefined(); // never mutated
  });

  it("refuses a corner that would turn the wall inside out", () => {
    const before = read();
    const s = shape(before, WALL);
    expect(moveHandle(before, s, handle(s, "top left corner"), 0.9, 0.42)).toBe(before);
    expect(moveHandle(before, s, handle(s, "top left corner"), 0.5, 0.69)).toBe(before);
  });

  it("moves the walls of a straight view with one ground line", () => {
    const before = read();
    const s = shape(before, BOX);
    const after = moveHandle(before, s, handle(s, "ground line"), 0.9, 0.75);
    expect(after.marks?.views[0]).toMatchObject({ ground_y: 0.75, checked: true });
    expect(after.marks?.views[0]?.boxes[0]).toMatchObject({ x0: 0.1, x1: 0.3 });
  });

  it("moves a window without vouching for its wall, and keeps it in the picture", () => {
    const before = read();
    const after = moveOpening(before, shape(before, `${WALL}.openings.0`), 0.9, 0.01);
    const wall = after.marks?.angled[0]?.walls[0];
    expect(wall?.openings[0]).toMatchObject({ x0: 0.95, x1: 1, y0: 0.41, y1: 0.51 });
    expect(wall?.checked).toBeUndefined();
  });

  it("adds and removes windows and walls", () => {
    const more = addWindow(read(), shape(read(), BOX));
    expect(more.marks?.views[0]?.openings).toHaveLength(2);
    const fewer = removeShape(more, shape(more, "marks.views.0.openings.0"));
    expect(fewer.marks?.views[0]?.openings).toHaveLength(1);
    const noWall = removeShape(fewer, shape(fewer, WALL));
    expect(noWall.marks?.angled).toEqual([]);
    const area = { x0: 0.4, y0: 0, x1: 1, y1: 1 };
    // Joins the walls of the same photo; starts a photo of its own elsewhere.
    expect(addWall(read(), "main", "front", area).marks?.angled[0]?.walls).toHaveLength(2);
    expect(addWall(noWall, "main", "front", area).marks?.angled).toHaveLength(1);
    expect(addWall({ ...read(), marks: null }, "main", "front", area).marks?.angled).toHaveLength(
      1,
    );
  });

  it("says which part and side a wall is", () => {
    const before = read();
    const after = setWallOf(before, shape(before, WALL), { volume: "garage", facade: "right" });
    expect(after.marks?.angled[0]?.walls[0]).toMatchObject({ volume: "garage", facade: "right" });
  });

  it("changes the roof and floors of one part of the house", () => {
    let r = read();
    expect(volumesOf(r).map(roofChoice)).toEqual(["gable_along", "flat"]);
    r = setRoof(r, "main", "hip");
    expect(volumesOf(r)[0]?.roof).toMatchObject({ type: "hip", ridge: null, pitch_deg: 35 });
    r = setRoof(r, "garage", "gable_across");
    expect(volumesOf(r)[1]?.roof).toMatchObject({ type: "gable", ridge: "across_street" });
    r = setStoreys(r, "garage", 2);
    expect(volumesOf(r)[1]?.storeys).toBe(2);
    expect(volumesOf(r)[0]?.storeys).toBe(2);
    expect(r.sheet.building.shell.chimneys).toEqual([{ volume: "main" }]);
  });
});

describe("shutters", () => {
  it("puts them on one window and takes them off again", () => {
    const reading = parseReading(RAW)!;
    const shape = shapesOf(reading).find((s) => s.kind === "opening")!;
    expect(hasShutters(reading, shape)).toBe(false);
    const on = setShutters(reading, shape, true);
    expect(hasShutters(on, shape)).toBe(true);
    expect(hasShutters(setShutters(on, shape, false), shape)).toBe(false);
  });
});
