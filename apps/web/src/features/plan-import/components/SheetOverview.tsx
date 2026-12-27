"use client";

import { FileSearch, Ruler } from "lucide-react";

import { Badge } from "@/components/ui";
import type { ImportSheet } from "@/lib/api/schemas";
import { cn } from "@/lib/cn";

import { HouseScan, ScanLines } from "./HouseScan";

const KIND: Record<string, string> = {
  floor_plan: "Floor plan",
  elevation: "Elevation",
  section: "Section",
  render: "3D view",
  site_plan: "Site plan",
  roof_plan: "Roof plan",
  foundation_plan: "Foundation",
  detail: "Detail",
  sketch: "Sketch",
  schedule: "Schedule",
  notes: "Notes",
  other: "Other",
};

const ROOF: Record<string, string> = { flat: "Flat", gable: "Gable", hip: "Hip" };

function storeyName(index: number | null): string | null {
  if (index === null) return null;
  return index === 0 ? "ground floor" : `floor ${index + 1}`;
}

const HEX = /^#[0-9a-f]{6}$/i;

/** The colours read from the sheet, as label/hex pairs (only what was found). */
function colours(sheet: ImportSheet): [string, string][] {
  const b = sheet.building;
  const out: [string, string][] = [];
  if (b.facade_color && HEX.test(b.facade_color)) out.push(["Facade", b.facade_color]);
  if (b.roof_color && HEX.test(b.roof_color)) out.push(["Roof", b.roof_color]);
  if (b.window_frame_color && HEX.test(b.window_frame_color))
    out.push(["Window frames", b.window_frame_color]);
  return out;
}

/** The building facts written or drawn on the sheet, as label/value pairs (only what was found). */
function facts(sheet: ImportSheet): [string, string][] {
  const b = sheet.building;
  const out: [string, string][] = [];
  if (b.storeys !== null) out.push(["Storeys", String(b.storeys)]);
  if (b.floor_to_floor_m !== null) out.push(["Floor to floor", `${b.floor_to_floor_m} m`]);
  if (b.ceiling_height_m !== null) out.push(["Ceiling height", `${b.ceiling_height_m} m`]);
  if (b.roof_type !== null) {
    const pitch = b.roof_pitch_deg !== null ? ` · ${b.roof_pitch_deg}°` : "";
    out.push(["Roof", `${ROOF[b.roof_type] ?? b.roof_type}${pitch}`]);
  }
  if (b.roof_material) out.push(["Roof material", b.roof_material]);
  if (b.facade_material) out.push(["Facade material", b.facade_material]);
  if (b.facade_materials.length) out.push(["Facade", b.facade_materials.join(", ")]);
  if (b.garage !== null) out.push(["Garage", b.garage ? "Yes" : "No"]);
  return out;
}

/**
 * What the AI found on the whole sheet (docs/plan-import.md §6.3): every drawing outlined on the
 * uploaded picture, the building facts, how they were used, and — when the sheet has several
 * floor plans — which one becomes the building (choosing another one does not call the AI again).
 */
export function SheetOverview({
  sheet,
  original,
  onChoosePlan,
  busy,
}: {
  sheet: ImportSheet;
  original: string | null;
  onChoosePlan: (view: string) => void;
  busy: boolean;
}) {
  const readable = sheet.views.filter((v) => v.readable);
  const found = facts(sheet);
  const swatches = colours(sheet);
  return (
    <section className="flex flex-col gap-3" aria-label="What is on the sheet">
      <div className="flex items-center gap-2">
        <FileSearch size={15} className="text-fg-subtle" aria-hidden />
        <h3 className="text-sm font-medium text-fg">On this sheet: {sheet.summary}</h3>
      </div>

      {original && (
        <div className="relative mx-auto w-fit max-w-full">
          {/* eslint-disable-next-line @next/next/no-img-element -- a local object URL */}
          <img
            src={original}
            alt="The uploaded drawing"
            className="block max-h-72 w-auto max-w-full rounded-lg border border-line bg-white"
          />
          {sheet.views.map((v) => (
            <span
              key={v.ref}
              aria-hidden
              className={cn(
                "pointer-events-none absolute rounded-sm border",
                v.ref === sheet.plan_view
                  ? "border-2 border-accent bg-accent-soft/30"
                  : "border-dashed border-fg-subtle",
              )}
              style={{
                left: `${v.box.x0 * 100}%`,
                top: `${v.box.y0 * 100}%`,
                width: `${(v.box.x1 - v.box.x0) * 100}%`,
                height: `${(v.box.y1 - v.box.y0) * 100}%`,
              }}
            >
              <span
                className={cn(
                  "absolute left-0 top-0 rounded-br-sm px-1 text-2xs font-medium leading-4",
                  v.ref === sheet.plan_view
                    ? "bg-accent text-accent-fg"
                    : "bg-surface text-fg-muted",
                )}
              >
                {v.ref}
              </span>
            </span>
          ))}
          <ScanLines lines={sheet.lines ?? []} />
        </div>
      )}
      <HouseScan sides={sheet.sides ?? []} />

      <ul className="flex flex-col gap-1.5" aria-label="Drawings found">
        {sheet.views.map((v) => {
          const storey = v.kind === "floor_plan" ? storeyName(v.storey_index) : null;
          return (
            <li
              key={v.ref}
              className={cn(
                "flex items-start gap-2 rounded-lg border px-2.5 py-2 text-sm",
                v.ref === sheet.plan_view ? "border-accent bg-accent-soft" : "border-line",
              )}
            >
              <span className="mt-0.5 w-6 shrink-0 text-2xs font-semibold text-fg-subtle">
                {v.ref}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge tone={v.kind === "floor_plan" ? "accent" : "neutral"}>
                    {KIND[v.kind] ?? v.kind}
                  </Badge>
                  {v.title && <span className="font-medium text-fg">{v.title}</span>}
                  {storey && <span className="text-xs text-fg-subtle">{storey}</span>}
                  {!v.main_building && <Badge tone="warning">Other building</Badge>}
                </div>
                {v.summary && <p className="mt-0.5 text-xs text-fg-muted">{v.summary}</p>}
              </div>
              {readable.length > 1 && v.readable && (
                <label className="flex shrink-0 cursor-pointer items-center gap-1.5 text-xs text-fg-muted">
                  <input
                    type="radio"
                    name="sheet-plan"
                    className="accent-accent"
                    checked={v.ref === sheet.plan_view}
                    disabled={busy}
                    onChange={() => onChoosePlan(v.ref)}
                  />
                  Build this
                </label>
              )}
            </li>
          );
        })}
      </ul>

      {(found.length > 0 || swatches.length > 0 || sheet.building.facts.length > 0) && (
        <div className="rounded-lg border border-line px-3 py-2">
          <div className="mb-1.5 flex items-center gap-1.5 text-2xs uppercase tracking-wider text-fg-subtle">
            <Ruler size={12} aria-hidden />
            Read from the sheet
          </div>
          {found.length > 0 && (
            <dl className="grid grid-cols-2 gap-x-3 gap-y-1 text-sm">
              {found.map(([label, value]) => (
                <div key={label} className="flex min-w-0 flex-col">
                  <dt className="text-xs text-fg-subtle">{label}</dt>
                  <dd className="truncate text-fg" title={value}>
                    {value}
                  </dd>
                </div>
              ))}
            </dl>
          )}
          {swatches.length > 0 && (
            <ul className="mt-2 flex flex-wrap gap-x-3 gap-y-1" aria-label="Colours read">
              {swatches.map(([label, hex]) => (
                <li key={label} className="flex items-center gap-1.5 text-xs text-fg-muted">
                  {/* The swatch shows a colour read from the drawing (data, not a UI colour). */}
                  <span
                    aria-hidden
                    className="inline-block h-3.5 w-3.5 rounded-sm border border-line"
                    style={{ backgroundColor: hex }}
                  />
                  {label} <span className="font-mono text-fg-subtle">{hex}</span>
                </li>
              ))}
            </ul>
          )}
          {sheet.building.facts.length > 0 && (
            <ul className="mt-1.5 list-disc pl-4 text-xs text-fg-muted">
              {sheet.building.facts.map((f) => (
                <li key={f}>{f}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {sheet.applied.length > 0 && (
        <ul
          className="flex flex-col gap-1 text-xs text-fg-muted"
          aria-label="Used for the building"
        >
          {sheet.applied.map((a) => (
            <li key={a} className="flex gap-1.5">
              <span aria-hidden className="text-accent-text">
                •
              </span>
              {a}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
