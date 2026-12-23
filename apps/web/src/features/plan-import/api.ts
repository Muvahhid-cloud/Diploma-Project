// Floor-plan import (docs/plan-import.md): the server reads and recognises the drawing; the
// client only uploads the file and shows what came back.
import { apiRequest } from "@/lib/api/client";
import {
  type ImportUnit,
  importPreviewSchema,
  importRefineSchema,
  versionSchema,
} from "@/lib/api/schemas";

export interface ImportOptions {
  unit?: ImportUnit | null;
  storeyHeight?: number | null;
  /** Pictures only (S2): the house's overall width along the street; the shell is scaled to it. */
  knownWidth?: number | null;
  name?: string | null;
  /** Images/PDFs: the reading returned by the preview, sent back with the import. */
  reading?: unknown;
  /** Images/PDFs: the floor plan of the sheet to build (a view ref such as "V2"). */
  plan?: string | null;
}

function form(file: File, options: ImportOptions): FormData {
  const data = new FormData();
  data.append("file", file, file.name);
  if (options.unit) data.append("unit", options.unit);
  if (options.storeyHeight) data.append("storey_height_m", String(options.storeyHeight));
  if (options.knownWidth) data.append("known_width_m", String(options.knownWidth));
  if (options.name?.trim()) data.append("name", options.name.trim());
  if (options.reading) data.append("reading", JSON.stringify(options.reading));
  if (options.plan) data.append("plan", options.plan);
  return data;
}

const imports = (projectId: string) => `/projects/${encodeURIComponent(projectId)}/imports`;

/** What the drawing would become (nothing is stored). */
export function previewImport(projectId: string, file: File, options: ImportOptions = {}) {
  return apiRequest(`${imports(projectId)}/preview`, importPreviewSchema, {
    method: "POST",
    body: form(file, options),
  });
}

/** Import the drawing as a new version (the server recognises the file again). */
export function createImport(projectId: string, file: File, options: ImportOptions = {}) {
  return apiRequest(imports(projectId), versionSchema, {
    method: "POST",
    body: form(file, options),
  });
}

/**
 * N4 step 4: the AI compares the house (a still of the preview, `snapshot`) with the picture on
 * the sheet and returns the reading with a corrected composition; preview with it to rebuild.
 */
export function refineImport(projectId: string, file: File, reading: unknown, snapshot: Blob) {
  const data = new FormData();
  data.append("file", file, file.name);
  data.append("reading", JSON.stringify(reading));
  data.append("snapshot", snapshot, "house.png");
  return apiRequest(`${imports(projectId)}/refine`, importRefineSchema, {
    method: "POST",
    body: data,
  });
}
