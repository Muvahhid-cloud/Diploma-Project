import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { demoModelJson } from "@/engine/test-fixtures";
import { ApiError } from "@/lib/api/errors";
import type { ImportPreview, Version } from "@/lib/api/schemas";

import { createImport, previewImport, refineImport } from "../api";
import { snapshotModel } from "../snapshot";
import { PlanImportPanel } from "./PlanImportPanel";

vi.mock("../api", () => ({ previewImport: vi.fn(), createImport: vi.fn(), refineImport: vi.fn() }));
// No WebGL in the test environment: the 3D still is a stand-in blob.
vi.mock("../snapshot", () => ({ snapshotModel: vi.fn() }));
const preview = vi.mocked(previewImport);
const create = vi.mocked(createImport);
const refine = vi.mocked(refineImport);
const snapshot = vi.mocked(snapshotModel);

const PREVIEW: ImportPreview = {
  file_name: "house.dxf",
  source: "drawing",
  unit: "mm",
  notes: [],
  counts: { walls: 5, doors: 2, windows: 2, rooms: 2 },
  warnings: [
    { code: "ROOM_UNLABELED", message: "Room 2: no known room name was found.", at: [8, 4] },
  ],
  model: demoModelJson(),
  issues: [
    {
      severity: "warning",
      code: "RULE_GLAZING_RATIO",
      path: "/elements/0",
      message: "Living room: too little glazing.",
    },
  ] as ImportPreview["issues"],
  can_import: true,
  reading: null,
  ai_model: null,
};

function setup() {
  const onImported = vi.fn();
  const qc = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <PlanImportPanel projectId="p1" onImported={onImported} />
    </QueryClientProvider>,
  );
  return { onImported };
}

const dxf = () => new File(["0\nSECTION\n"], "house.dxf", { type: "application/dxf" });

describe("PlanImportPanel", () => {
  beforeEach(() => {
    preview.mockReset();
    create.mockReset();
    refine.mockReset();
    snapshot.mockReset();
  });

  it("reads a dropped-in drawing, shows the recognised plan and imports it", async () => {
    preview.mockResolvedValue(PREVIEW);
    create.mockResolvedValue({ id: "v9" } as Version);
    const { onImported } = setup();
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), dxf());

    expect(await screen.findByText("Building recognised")).toBeInTheDocument();
    expect(preview).toHaveBeenCalledWith("p1", expect.any(File), {
      unit: null,
      storeyHeight: null,
      knownWidth: null,
      name: null,
    });
    const plan = screen.getByRole("img", { name: "Recognised floor plan" });
    expect(plan.querySelector("svg")).not.toBeNull(); // drawn by the plan engine
    // Every problem is shown: recognition warnings and rules findings.
    expect(screen.getByText(/no known room name/)).toBeInTheDocument();
    expect(screen.getByText(/too little glazing/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Import as a new version" }));
    await waitFor(() => expect(onImported).toHaveBeenCalledWith("v9"));
  });

  it("removes the chosen file and its preview", async () => {
    preview.mockResolvedValue(PREVIEW);
    setup();
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), dxf());
    expect(await screen.findByText("Building recognised")).toBeInTheDocument();
    expect(screen.getByTitle("house.dxf")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Remove the file" }));
    expect(screen.queryByText("Building recognised")).toBeNull();
    expect(screen.getByText("Drop a floor plan here or click to choose")).toBeInTheDocument();
  });

  it("sends the chosen unit, height and name", async () => {
    preview.mockResolvedValue(PREVIEW);
    setup();
    await userEvent.selectOptions(screen.getByLabelText("Drawing unit"), "cm");
    await userEvent.type(screen.getByLabelText("Floor-to-floor height (m)"), "3.2");
    await userEvent.type(screen.getByLabelText("Name (optional)"), "Steppe house");
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), dxf());
    await waitFor(() =>
      expect(preview).toHaveBeenCalledWith("p1", expect.any(File), {
        unit: "cm",
        storeyHeight: 3.2,
        knownWidth: null,
        name: "Steppe house",
      }),
    );
  });

  it("sends the known house width for pictures on preview and import (S2)", async () => {
    preview.mockResolvedValue({ ...PREVIEW, source: "ai_reading", reading: {}, ai_model: "m" });
    create.mockResolvedValue({ id: "v5" } as Version);
    const { onImported } = setup();
    const field = screen.getByRole("spinbutton", { name: "Known house width (m)" });
    expect(field).toHaveAccessibleDescription(/overall width along the street/);
    await userEvent.type(field, "12.5");
    const png = new File([new Uint8Array([137, 80, 78, 71])], "house.png", { type: "image/png" });
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), png);
    await waitFor(() =>
      expect(preview).toHaveBeenCalledWith(
        "p1",
        expect.any(File),
        expect.objectContaining({ knownWidth: 12.5 }),
      ),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Import as a new version" }));
    await waitFor(() => expect(onImported).toHaveBeenCalledWith("v5"));
    expect(create).toHaveBeenCalledWith(
      "p1",
      expect.any(File),
      expect.objectContaining({ knownWidth: 12.5 }),
    );
  });

  it("refuses a known width outside 4-60 m and hides it for DXF drawings", async () => {
    preview.mockResolvedValue(PREVIEW);
    setup();
    await userEvent.type(screen.getByLabelText("Known house width (m)"), "80");
    expect(screen.getByRole("alert")).toHaveTextContent("Use a width between 4 and 60 m.");
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), dxf());
    expect(await screen.findByText("Building recognised")).toBeInTheDocument();
    expect(screen.queryByLabelText("Known house width (m)")).toBeNull();
    expect(preview).toHaveBeenCalledWith(
      "p1",
      expect.any(File),
      expect.objectContaining({ knownWidth: null }),
    );
    expect(screen.getByRole("button", { name: "Import as a new version" })).toBeEnabled();
  });

  it("blocks the import while the building has errors", async () => {
    preview.mockResolvedValue({
      ...PREVIEW,
      can_import: false,
      issues: [
        {
          severity: "error",
          code: "WALL_NOT_ON_SLAB",
          path: "/elements/3",
          message: "Wall 1 is not on a slab.",
        },
      ] as ImportPreview["issues"],
    });
    setup();
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), dxf());
    expect(await screen.findByText("Not ready to import")).toBeInTheDocument();
    expect(screen.getByText("Wall 1 is not on a slab.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Import as a new version" })).toBeDisabled();
  });

  it("does not call our own reader an AI", async () => {
    const reading = { is_floor_plan: true, rooms: [] };
    preview.mockResolvedValue({
      ...PREVIEW,
      source: "ai_reading",
      reading,
      ai_model: "buildai-plan-reader",
    });
    setup();
    const png = new File([new Uint8Array([137, 80, 78, 71])], "plan.png", { type: "image/png" });
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), png);
    expect(await screen.findByText("Read by BuildAI")).toBeInTheDocument();
    expect(screen.queryByText("Read by AI")).not.toBeInTheDocument();
  });

  it("sends an AI reading back with the import of an image", async () => {
    const reading = { is_floor_plan: true, rooms: [] };
    preview.mockResolvedValue({ ...PREVIEW, source: "ai_reading", reading, ai_model: "m" });
    create.mockResolvedValue({ id: "v2" } as Version);
    const { onImported } = setup();
    const png = new File([new Uint8Array([137, 80, 78, 71])], "plan.png", { type: "image/png" });
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), png);
    expect(await screen.findByText("Read by AI")).toBeInTheDocument();
    expect(screen.getByAltText("The uploaded floor plan")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Import as a new version" }));
    await waitFor(() => expect(onImported).toHaveBeenCalledWith("v2"));
    expect(create).toHaveBeenCalledWith(
      "p1",
      expect.any(File),
      expect.objectContaining({ reading }),
    );
  });

  it("shows every drawing on the sheet and builds another floor plan without a new AI read", async () => {
    const reading = { sheet: { is_architectural: true }, plans: [] };
    const box = { x0: 0, y0: 0, x1: 0.5, y1: 1 };
    const sheet: NonNullable<ImportPreview["sheet"]> = {
      summary: "2 floor plans and 1 elevation",
      views: [
        {
          ref: "V1",
          kind: "floor_plan",
          title: "Ground floor",
          summary: "Living, garage.",
          box,
          storey_index: 0,
          main_building: true,
          readable: true,
        },
        {
          ref: "V2",
          kind: "floor_plan",
          title: "First floor",
          summary: "Bedrooms.",
          box,
          storey_index: 1,
          main_building: true,
          readable: true,
        },
        {
          ref: "V3",
          kind: "elevation",
          title: "Front",
          summary: "Hip roof.",
          box,
          storey_index: null,
          main_building: true,
          readable: false,
        },
      ],
      building: {
        storeys: 2,
        floor_to_floor_m: null,
        ceiling_height_m: 2.7,
        roof_type: "hip",
        roof_pitch_deg: 22.5,
        garage: true,
        facade_materials: [],
        roof_material: null,
        facts: ["Colorbond garage door"],
      },
      plan_view: "V1",
      applied: ["Hip roof from the elevations, 22.5° as written."],
      sides: [
        { facade: "front", basis: "measured", windows: 5, doors: 1 },
        { facade: "rear", basis: "guessed", windows: 4, doors: 1 },
      ],
      lines: [
        {
          kind: "wall",
          points: [
            [0.1, 0.2],
            [0.4, 0.2],
            [0.4, 0.6],
            [0.1, 0.6],
          ],
        },
      ],
    };
    const first = { ...PREVIEW, source: "ai_reading" as const, reading, ai_model: "m", sheet };
    preview.mockResolvedValueOnce(first);
    preview.mockResolvedValueOnce({ ...first, sheet: { ...sheet, plan_view: "V2" } });
    create.mockResolvedValue({ id: "v3" } as Version);
    const { onImported } = setup();
    const png = new File([new Uint8Array([137, 80, 78, 71])], "sheet.png", { type: "image/png" });
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), png);

    expect(
      await screen.findByText(/On this sheet: 2 floor plans and 1 elevation/),
    ).toBeInTheDocument();
    const drawings = screen.getByRole("list", { name: "Drawings found" });
    expect(drawings).toHaveTextContent("Front");
    // What was seen and what was guessed are told apart, and the marks lie over the picture.
    const sides = screen.getByRole("list", { name: "Sides of the house" });
    expect(sides).toHaveTextContent("FrontMeasured5 windows, 1 door");
    expect(sides).toHaveTextContent("BackGuessed4 windows, 1 door");
    expect(screen.getByRole("img", { name: /found on the picture/ })).toBeInTheDocument();
    expect(screen.getByText("Hip · 22.5°")).toBeInTheDocument();
    expect(screen.getByText("Colorbond garage door")).toBeInTheDocument();
    expect(screen.getByText(/Hip roof from the elevations/)).toBeInTheDocument();

    const radios = screen.getAllByRole("radio", { name: "Build this" });
    expect(radios).toHaveLength(2);
    await userEvent.click(radios[1]!);
    await waitFor(() =>
      expect(preview).toHaveBeenLastCalledWith(
        "p1",
        expect.any(File),
        expect.objectContaining({ reading, plan: "V2" }),
      ),
    );
    await waitFor(() => expect(screen.getAllByRole("radio")[1]).toBeChecked());
    await userEvent.click(screen.getByRole("button", { name: "Import as a new version" }));
    await waitFor(() => expect(onImported).toHaveBeenCalledWith("v3"));
    expect(create).toHaveBeenCalledWith(
      "p1",
      expect.any(File),
      expect.objectContaining({ reading, plan: "V2" }),
    );
  });

  it("compares the 3D house with the picture and previews the corrected reading (N4)", async () => {
    const reading = { sheet: { is_architectural: true }, plans: [] };
    const corrected = { sheet: { is_architectural: true, corrected: true }, plans: [] };
    const box = { x0: 0, y0: 0, x1: 0.5, y1: 1 };
    const sheet: NonNullable<ImportPreview["sheet"]> = {
      summary: "1 floor plan and 1 3D view",
      views: [
        {
          ref: "V1",
          kind: "floor_plan",
          title: "Ground floor",
          summary: "Rooms.",
          box,
          storey_index: 0,
          main_building: true,
          readable: true,
        },
        {
          ref: "V2",
          kind: "render",
          title: null,
          summary: "The house.",
          box,
          storey_index: null,
          main_building: true,
          readable: false,
        },
      ],
      building: { facade_materials: [], facts: [] },
      plan_view: "V1",
      applied: [],
    } as unknown as NonNullable<ImportPreview["sheet"]>;
    preview.mockResolvedValue({ ...PREVIEW, source: "ai_reading", reading, ai_model: "m", sheet });
    snapshot.mockResolvedValue(new Blob(["png"], { type: "image/png" }));
    refine.mockResolvedValue({
      reading: corrected,
      differences: ["The upper floor is glass toward the garden."],
      ai_model: "m",
    });
    setup();
    const png = new File([new Uint8Array([137, 80, 78, 71])], "sheet.png", { type: "image/png" });
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), png);
    await userEvent.click(
      await screen.findByRole("button", { name: "Compare with the picture (AI)" }),
    );
    expect(
      await screen.findByText("The upper floor is glass toward the garden."),
    ).toBeInTheDocument();
    expect(refine).toHaveBeenCalledWith("p1", expect.any(File), reading, expect.any(Blob));
    await waitFor(() =>
      expect(preview).toHaveBeenLastCalledWith(
        "p1",
        expect.any(File),
        expect.objectContaining({ reading: corrected, plan: "V1" }),
      ),
    );
  });

  it("shows the server's message for a file it cannot read", async () => {
    preview.mockRejectedValue(
      new ApiError(415, "IMPORT_FORMAT_UNSUPPORTED", "DWG files cannot be read directly."),
    );
    setup();
    await userEvent.upload(screen.getByLabelText("Floor-plan drawing"), dxf());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "DWG files cannot be read directly.",
    );
  });
});
