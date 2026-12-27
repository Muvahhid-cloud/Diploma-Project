import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { ImportSheet } from "@/lib/api/schemas";

import { parseReading } from "../marks-edit";
import { PhotoEditor } from "./PhotoEditor";

const sheet = {
  building: {
    shell: { volumes: [{ key: "main", x_m: 0, y_m: 0, width_m: 10, depth_m: 9 }] },
  },
  views: [
    {
      ref: "V1",
      kind: "render",
      title: null,
      summary: "",
      box: { x0: 0, y0: 0, x1: 1, y1: 1 },
      storey_index: null,
      main_building: true,
      readable: false,
    },
  ],
} as unknown as ImportSheet;

function setup() {
  const reading = parseReading({
    sheet: {
      building: {
        shell: {
          volumes: [
            {
              key: "main",
              x_m: 0,
              y_m: 0,
              width_m: 10,
              depth_m: 9,
              storeys: 2,
              roof: { type: "hip", ridge: null },
            },
          ],
        },
      },
    },
    marks: {
      views: [],
      angled: [
        {
          walls: [
            {
              volume: "main",
              facade: "front",
              left_x: 0.2,
              left_top_y: 0.3,
              left_bottom_y: 0.8,
              right_x: 0.8,
              right_top_y: 0.4,
              right_bottom_y: 0.7,
              openings: [{ kind: "window", x0: 0.4, y0: 0.5, x1: 0.5, y1: 0.6 }],
            },
          ],
        },
      ],
    },
  });
  if (!reading) throw new Error("fixture");
  const onBuild = vi.fn();
  const { container } = render(
    <PhotoEditor
      image="blob:photo"
      sheet={sheet}
      reading={reading}
      busy={false}
      error={null}
      onBuild={onBuild}
      onClose={vi.fn()}
    />,
  );
  const img = container.querySelector("img");
  if (!img) throw new Error("no picture");
  Object.defineProperty(img, "naturalWidth", { value: 1000 });
  Object.defineProperty(img, "naturalHeight", { value: 600 });
  fireEvent.load(img);
  return { onBuild };
}

describe("PhotoEditor", () => {
  it("builds nothing until something was corrected", () => {
    setup();
    expect(screen.getByRole("button", { name: "Rebuild the house" })).toBeDisabled();
  });

  it("moves a corner with the keyboard, undoes it, and rebuilds with the correction", async () => {
    const { onBuild } = setup();
    const corner = screen.getByRole("button", { name: "main wall, front: top left corner" });
    fireEvent.keyDown(corner, { key: "ArrowRight", shiftKey: true });
    fireEvent.keyDown(corner, { key: "ArrowDown" });
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await userEvent.click(screen.getByRole("button", { name: "Rebuild the house" }));
    expect(onBuild.mock.calls[0]?.[0].marks.angled[0].walls[0]).toMatchObject({
      left_x: 0.21,
      left_top_y: 0.3,
      checked: true,
    });
  });

  it("changes the roof and the floors of the house", async () => {
    const { onBuild } = setup();
    expect(screen.getByRole("button", { name: "Hip" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(screen.getByRole("button", { name: "Gable, slope to the street" }));
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Floors" }), "1");
    await userEvent.click(screen.getByRole("button", { name: "Rebuild the house" }));
    expect(onBuild.mock.calls[0]?.[0].sheet.building.shell.volumes[0]).toMatchObject({
      storeys: 1,
      roof: { type: "gable", ridge: "along_street" },
    });
  });

  it("adds a garage, sizes it, and removes it again", async () => {
    const { onBuild } = setup();
    expect(screen.queryByRole("button", { name: "Remove Main house" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Garage" }));
    const garage = within(screen.getByRole("region", { name: "Garage" }));
    const width = garage.getByRole("spinbutton", { name: "Width (m)" });
    await userEvent.clear(width);
    await userEvent.type(width, "6{Enter}");
    await userEvent.click(screen.getByRole("button", { name: "Rebuild the house" }));
    const sent = onBuild.mock.calls[0]?.[0];
    expect(sent.marks.placed).toBe(true);
    expect(sent.sheet.building.shell.volumes[1]).toMatchObject({ garage: true, width_m: 6 });
    await userEvent.click(screen.getByRole("button", { name: "Remove Garage" }));
    expect(screen.queryByRole("region", { name: "Garage" })).toBeNull();
  });

  it("does not build a part that stands loose", async () => {
    setup();
    await userEvent.click(screen.getByRole("button", { name: "Garage" }));
    const plan = screen.getByRole("button", { name: "Garage, 4.0 by 6.5 metres" });
    fireEvent.keyDown(plan, { key: "ArrowRight", shiftKey: true });
    expect(screen.getByRole("alert")).toHaveTextContent("does not touch the rest of the house");
    expect(screen.getByRole("button", { name: "Rebuild the house" })).toBeDisabled();
  });
});
