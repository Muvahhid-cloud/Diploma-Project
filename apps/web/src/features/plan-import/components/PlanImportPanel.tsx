"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  CheckCircle2,
  FileImage,
  FileText,
  FileUp,
  Layers,
  PencilRuler,
  ScanEye,
  X,
} from "lucide-react";
import { type DragEvent, useEffect, useId, useMemo, useRef, useState } from "react";

import { Badge, Button, Callout, IconButton, Input, Select, Spinner } from "@/components/ui";
import { buildPlanDrawing } from "@/engine/drawing/plan";
import { renderPlanSvg } from "@/engine/drawing/svg";
import { parseBuildingModel } from "@/engine/model/parse";
import { projectKeys } from "@/features/projects/api";
import { versionKeys } from "@/features/versions/api";
import { ApiError } from "@/lib/api/errors";
import type { ImportPreview, ImportUnit } from "@/lib/api/schemas";
import { cn } from "@/lib/cn";

import { createImport, type ImportOptions, previewImport, refineImport } from "../api";
import { type EditableReading, parseReading } from "../marks-edit";
import { snapshotModel } from "../snapshot";
import { PhotoEditor } from "./PhotoEditor";
import { SheetOverview } from "./SheetOverview";

/** `ai_model` of a page read by our own reader (docs/recognizer.md), not by an AI service. */
const OWN_READER = "buildai-plan-reader";

const ACCEPT = ".dxf,.pdf,.png,.jpg,.jpeg,.webp";

function formatSize(bytes: number): string {
  return bytes >= 1024 * 1024
    ? `${(bytes / 1024 / 1024).toFixed(1)} MB`
    : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

const UNITS: { value: "" | ImportUnit; label: string }[] = [
  { value: "", label: "From the file" },
  { value: "mm", label: "Millimetres" },
  { value: "cm", label: "Centimetres" },
  { value: "m", label: "Metres" },
  { value: "in", label: "Inches" },
  { value: "ft", label: "Feet" },
];

/** The recognised plan drawn by the same engine as the floor-plan view (texts are escaped). */
function planPreviewSvg(model: unknown): string | null {
  try {
    const index = parseBuildingModel(model);
    const level = index.levels[0];
    return level ? renderPlanSvg(buildPlanDrawing(index, level.id)) : null;
  } catch {
    return null;
  }
}

const isDxf = (f: File) => /\.dxf$/i.test(f.name);

function message(error: unknown): string {
  return error instanceof ApiError ? error.message : "The drawing could not be read.";
}

/**
 * "From a drawing": upload a DXF floor plan, review what was recognised, import it as a new
 * version (docs/plan-import.md). The server reads and recognises the file both times; the client
 * never sends a model.
 */
export function PlanImportPanel({
  projectId,
  onImported,
}: {
  projectId: string;
  /** The new version; the editor opens it and plays the construction. */
  onImported: (versionId: string) => void;
}) {
  const qc = useQueryClient();
  const inputId = useId();
  const widthHintId = useId();
  const input = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [unit, setUnit] = useState<"" | ImportUnit>("");
  const [height, setHeight] = useState("");
  const [width, setWidth] = useState("");
  const [name, setName] = useState("");
  const [dragging, setDragging] = useState(false);

  // The last preview stays shown while another one is prepared (e.g. another floor plan).
  const [result, setResult] = useState<ImportPreview | null>(null);

  // The known width only applies to pictures (images/PDFs), never to a DXF drawing.
  const options = (f: File): ImportOptions => ({
    unit: unit || null,
    storeyHeight: height ? Number(height) : null,
    knownWidth: !isDxf(f) && width ? Number(width) : null,
    name: name || null,
  });
  const preview = useMutation({
    // `reuse`: the AI reading of the previous preview, sent back (no second AI call).
    mutationFn: ({ f, reuse }: { f: File; reuse?: Pick<ImportOptions, "reading" | "plan"> }) =>
      previewImport(projectId, f, { ...options(f), ...reuse }),
    onSuccess: (data) => setResult(data),
  });
  // N4 step 4: the AI compares a still of the preview with the picture on the sheet; its
  // corrected composition is previewed again (deterministic rebuild, same checks).
  const [differences, setDifferences] = useState<string[] | null>(null);
  const refine = useMutation({
    mutationFn: async () => {
      if (!file || !result?.model || !result.reading) throw new Error("Nothing to compare yet.");
      const snapshot = await snapshotModel(result.model);
      return refineImport(projectId, file, result.reading, snapshot);
    },
    onSuccess: (data) => {
      setDifferences(data.differences);
      if (file)
        preview.mutate({
          f: file,
          reuse: { reading: data.reading, plan: result?.sheet?.plan_view ?? null },
        });
    },
  });
  const hasPicture = Boolean(result?.sheet?.views.some((v) => v.kind === "render"));
  const create = useMutation({
    mutationFn: (f: File) =>
      createImport(projectId, f, {
        ...options(f),
        reading: result?.reading ?? null,
        plan: result?.sheet?.plan_view ?? null,
      }),
    onSuccess: async (version) => {
      await Promise.all([
        qc.invalidateQueries({ queryKey: versionKeys.list(projectId) }),
        qc.invalidateQueries({ queryKey: projectKeys.detail(projectId) }),
        qc.invalidateQueries({ queryKey: projectKeys.all }),
      ]);
      onImported(version.id);
    },
  });

  const choose = (f: File | undefined | null) => {
    if (!f) return;
    setFile(f);
    setResult(null);
    setDifferences(null);
    refine.reset();
    create.reset();
    preview.mutate({ f });
  };
  /** Same file, new settings or another floor plan: an AI reading is reused, never redone. */
  const again = (plan?: string) => {
    if (!file) return;
    create.reset();
    const reading = result?.reading;
    preview.mutate(
      reading
        ? { f: file, reuse: { reading, plan: plan ?? result?.sheet?.plan_view ?? null } }
        : { f: file },
    );
  };
  // The scanner's lines put right by hand (§6.19): the corrected reading is built again, no AI.
  const [correcting, setCorrecting] = useState(false);
  const editable = useMemo(() => parseReading(result?.reading), [result?.reading]);
  const rebuild = (reading: EditableReading) => {
    if (!file) return;
    create.reset();
    setDifferences(null);
    preview.mutate(
      { f: file, reuse: { reading, plan: result?.sheet?.plan_view ?? null } },
      { onSuccess: () => setCorrecting(false) },
    );
  };
  const clear = () => {
    setFile(null);
    setResult(null);
    setDifferences(null);
    refine.reset();
    preview.reset();
    create.reset();
    if (input.current) input.current.value = "";
  };
  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    choose(e.dataTransfer.files[0]);
  };

  // The uploaded picture, shown next to what was recognised (images only).
  const original = useMemo(
    () => (file && /\.(png|jpe?g|webp)$/i.test(file.name) ? URL.createObjectURL(file) : null),
    [file],
  );
  useEffect(() => () => (original ? URL.revokeObjectURL(original) : undefined), [original]);
  const svg = useMemo(() => (result?.model ? planPreviewSvg(result.model) : null), [result]);
  const heightValid = !height || (Number(height) >= 2.4 && Number(height) <= 4);
  // Shown before a file is chosen (settings are sent with the first read) and for pictures.
  const showWidth = !file || !isDxf(file);
  const widthValid = !showWidth || !width || (Number(width) >= 4 && Number(width) <= 60);
  const settingsValid = heightValid && widthValid;

  return (
    <div className="flex h-full flex-col gap-4 overflow-y-auto p-4">
      <div className="flex gap-3">
        <span
          aria-hidden
          className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent-text"
        >
          <Layers size={18} />
        </span>
        <div>
          <h2 className="text-base font-semibold text-fg">Import a floor plan or photo</h2>
          <p className="text-sm text-fg-muted">
            Upload a plan (DXF, PDF or image) or a photo of a house. Its walls, doors and windows
            are recognised, and you review the result before it becomes a version.
          </p>
        </div>
      </div>

      <input
        ref={input}
        id={inputId}
        type="file"
        accept={ACCEPT}
        className="sr-only"
        aria-label="Floor-plan drawing"
        onChange={(e) => choose(e.target.files?.[0])}
      />
      {file ? (
        <div className="flex items-center gap-3 rounded-xl border border-line bg-surface px-3 py-2.5 shadow-xs">
          <span
            aria-hidden
            className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-bg-subtle text-fg-muted"
          >
            {/\.(png|jpe?g|webp)$/i.test(file.name) ? (
              <FileImage size={18} />
            ) : (
              <FileText size={18} />
            )}
          </span>
          <div className="min-w-0 flex-1">
            <p className="truncate text-sm font-medium text-fg" title={file.name}>
              {file.name}
            </p>
            <p className="text-xs text-fg-subtle">{formatSize(file.size)}</p>
          </div>
          <IconButton label="Remove the file" onClick={clear} disabled={create.isPending}>
            <X size={16} />
          </IconButton>
        </div>
      ) : (
        <label
          htmlFor={inputId}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={onDrop}
          className={cn(
            "flex cursor-pointer flex-col items-center gap-2 rounded-xl border-2 border-dashed px-4 py-7 text-center transition-colors",
            dragging ? "border-accent bg-accent-soft" : "border-line hover:border-line-strong",
          )}
        >
          <FileUp size={22} className="text-fg-subtle" aria-hidden />
          <span className="text-sm font-medium text-fg">
            Drop a floor plan here or click to choose
          </span>
          <span className="text-xs text-fg-subtle">DXF, PDF, PNG or JPG · up to 20 MB</span>
        </label>
      )}

      <div className="grid grid-cols-2 gap-3">
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Drawing unit
          <Select value={unit} onChange={(e) => setUnit(e.target.value as "" | ImportUnit)}>
            {UNITS.map((u) => (
              <option key={u.value} value={u.value}>
                {u.label}
              </option>
            ))}
          </Select>
        </label>
        <label className="flex flex-col gap-1 text-xs text-fg-muted">
          Floor-to-floor height (m)
          <Input
            type="number"
            min={2.4}
            max={4}
            step={0.1}
            placeholder="3.0"
            value={height}
            onChange={(e) => setHeight(e.target.value)}
            aria-invalid={!heightValid}
          />
        </label>
        {showWidth && (
          <div className="col-span-2 flex flex-col gap-1">
            <label className="flex flex-col gap-1 text-xs text-fg-muted">
              Known house width (m)
              <Input
                type="number"
                min={4}
                max={60}
                step={0.1}
                placeholder="12.0"
                value={width}
                onChange={(e) => setWidth(e.target.value)}
                aria-invalid={!widthValid}
                aria-describedby={widthHintId}
              />
            </label>
            <p id={widthHintId} className="text-xs text-fg-subtle">
              Optional: the house&apos;s overall width along the street. The house read from the
              pictures is scaled to it.
            </p>
          </div>
        )}
        <label className="col-span-2 flex flex-col gap-1 text-xs text-fg-muted">
          Name (optional)
          <Input
            maxLength={200}
            placeholder={file ? file.name.replace(/\.[^.]+$/, "") : "Imported plan"}
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
      </div>
      {!heightValid && (
        <p className="text-xs text-red-600" role="alert">
          Use a height between 2.4 and 4.0 m.
        </p>
      )}
      {!widthValid && (
        <p className="text-xs text-red-600" role="alert">
          Use a width between 4 and 60 m.
        </p>
      )}
      {file && (unit || height || (showWidth && width)) && (
        <Button
          variant="outline"
          size="sm"
          onClick={() => again()}
          disabled={!settingsValid || preview.isPending}
        >
          {result?.reading ? "Apply these settings" : "Read again with these settings"}
        </Button>
      )}

      {preview.isPending && (
        <div className="flex items-center gap-2 text-sm text-fg-muted" role="status">
          <Spinner />
          {result?.reading
            ? "Building from the reading…"
            : file && !/\.dxf$/i.test(file.name)
              ? "The AI is reading the whole sheet, then each floor plan on it — this can take a minute…"
              : "Reading the drawing…"}
        </div>
      )}
      {preview.isError && (
        <Callout tone="danger" role="alert">
          {message(preview.error)}
        </Callout>
      )}
      {result && (
        <PreviewResult
          result={result}
          svg={svg}
          original={original}
          onChoosePlan={(view) => again(view)}
          busy={preview.isPending}
        />
      )}

      {original && editable && result?.sheet && !result.sheet.plan_view && (
        <div className="flex flex-col gap-2">
          <Button variant="secondary" onClick={() => setCorrecting(true)}>
            <PencilRuler className="size-4" aria-hidden />
            Correct the photo
          </Button>
          <p className="text-xs text-fg-muted">
            Is a wall, window or roof wrong, or a garage missing? Put it right on your photo and the
            house is rebuilt. Free, no AI.
          </p>
        </div>
      )}
      {correcting && original && editable && result?.sheet && (
        <PhotoEditor
          image={original}
          sheet={result.sheet}
          reading={editable}
          busy={preview.isPending}
          error={preview.isError ? message(preview.error) : null}
          onBuild={rebuild}
          onClose={() => setCorrecting(false)}
        />
      )}

      {result && result.source === "ai_reading" && Boolean(result.model) && hasPicture && (
        <div className="flex flex-col gap-2" aria-label="Compare with the picture">
          <Button
            variant="secondary"
            loading={refine.isPending}
            disabled={preview.isPending}
            onClick={() => refine.mutate()}
          >
            <ScanEye className="size-4" aria-hidden />
            Compare with the picture (AI)
          </Button>
          <p className="text-xs text-fg-muted">
            The AI compares this 3D house with the picture on your sheet and corrects its look
            (volumes, materials, glass, roof edge). About 1 cent.
          </p>
          {refine.isError && (
            <Callout tone="danger" role="alert">
              {message(refine.error)}
            </Callout>
          )}
          {differences && (
            <Callout tone={differences.length ? "info" : "success"}>
              {differences.length ? (
                <>
                  <p className="font-medium">Corrected after comparing with the picture:</p>
                  <ul className="mt-1 list-disc pl-4">
                    {differences.map((d) => (
                      <li key={d}>{d}</li>
                    ))}
                  </ul>
                </>
              ) : (
                "The 3D house already matches the picture."
              )}
            </Callout>
          )}
        </div>
      )}

      {result && (
        <div className="sticky bottom-0 -mx-4 mt-auto border-t border-line bg-surface px-4 py-3">
          {create.isError && (
            <Callout tone="danger" role="alert" className="mb-2">
              {message(create.error)}
            </Callout>
          )}
          <Button
            variant="primary"
            className="w-full"
            disabled={!result.can_import || !file || !settingsValid || preview.isPending}
            loading={create.isPending}
            onClick={() => file && create.mutate(file)}
          >
            Import as a new version
          </Button>
          {!result.can_import && (
            <p className="mt-2 text-xs text-fg-muted">
              The drawing can&apos;t be imported yet: see the problems above.
            </p>
          )}
        </div>
      )}
    </div>
  );
}

function PreviewResult({
  result,
  svg,
  original,
  onChoosePlan,
  busy,
}: {
  result: ImportPreview;
  svg: string | null;
  original: string | null;
  onChoosePlan: (view: string) => void;
  busy: boolean;
}) {
  const sheet = result.sheet ?? null;
  const errors = result.issues.filter((i) => i.severity === "error");
  const findings = result.issues.filter((i) => i.severity !== "error");
  const counts = [
    ["Rooms", result.counts.rooms],
    ["Walls", result.counts.walls],
    ["Doors", result.counts.doors],
    ["Windows", result.counts.windows],
  ] as const;
  return (
    <div className="flex flex-col gap-3" aria-label="Import preview">
      <div className="flex items-center gap-2 text-sm">
        {result.can_import ? (
          <CheckCircle2 size={16} className="text-green-600" aria-hidden />
        ) : (
          <AlertTriangle size={16} className="text-amber-600" aria-hidden />
        )}
        <span className="font-medium text-fg">
          {result.can_import ? "Building recognised" : "Not ready to import"}
        </span>
        {result.source === "ai_reading" ? (
          <Badge tone="accent">
            {result.ai_model === OWN_READER ? "Read by BuildAI" : "Read by AI"}
          </Badge>
        ) : (
          <Badge tone="neutral">{result.unit}</Badge>
        )}
      </div>
      {result.source === "ai_reading" && (
        <p className="text-xs text-fg-subtle">
          {result.ai_model === OWN_READER
            ? "BuildAI’s own reader read the floor plans on this page: rooms, walls, doors, windows, stairs and furniture. From a photo beside them it takes only the kind of roof and the colours."
            : "The AI read every drawing on the sheet, the rooms and sizes written on the floor plan, doors, windows and the building facts; the geometry is computed and checked by BuildAI."}{" "}
          Compare it with your drawing before importing.
        </p>
      )}
      <dl className="grid grid-cols-4 gap-2">
        {counts.map(([label, value]) => (
          <div key={label} className="rounded-lg border border-line px-2 py-1.5 text-center">
            <dt className="text-2xs uppercase tracking-wider text-fg-subtle">{label}</dt>
            <dd className="text-base font-semibold text-fg">{value}</dd>
          </div>
        ))}
      </dl>
      {sheet && (
        <SheetOverview sheet={sheet} original={original} onChoosePlan={onChoosePlan} busy={busy} />
      )}
      {!sheet && original && svg && (
        <figure className="m-0">
          <figcaption className="mb-1 text-2xs uppercase tracking-wider text-fg-subtle">
            Your drawing
          </figcaption>
          {/* eslint-disable-next-line @next/next/no-img-element -- a local object URL */}
          <img
            src={original}
            alt="The uploaded floor plan"
            className="max-h-64 w-full rounded-lg border border-line bg-white object-contain p-1"
          />
        </figure>
      )}
      {svg && original && (
        <p className="-mb-2 text-2xs uppercase tracking-wider text-fg-subtle">Recognised plan</p>
      )}
      {svg && (
        <div
          data-theme="light"
          className="overflow-hidden rounded-lg border border-line bg-white p-2 [&_svg]:h-auto [&_svg]:max-h-80 [&_svg]:w-full"
          role="img"
          aria-label="Recognised floor plan"
          dangerouslySetInnerHTML={{ __html: svg }}
        />
      )}
      {result.notes.map((n) => (
        <Callout key={n} tone="info">
          {n}
        </Callout>
      ))}
      {(result.warnings.length > 0 || errors.length > 0 || findings.length > 0) && (
        <ul className="flex flex-col gap-1.5 text-sm" aria-label="Problems found">
          {errors.map((i, k) => (
            <li key={`e${k}`} className="flex gap-2 text-red-700 dark:text-red-300">
              <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden />
              {i.message}
            </li>
          ))}
          {result.warnings.map((w, k) => (
            <li key={`w${k}`} className="flex gap-2 text-amber-800 dark:text-amber-200">
              <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden />
              {w.message}
            </li>
          ))}
          {findings.map((i, k) => (
            <li key={`f${k}`} className="flex gap-2 text-fg-muted">
              <AlertTriangle size={14} className="mt-0.5 shrink-0" aria-hidden />
              {i.message}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
