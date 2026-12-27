"use client";

import { Plus, RotateCcw, Trash2, Undo2 } from "lucide-react";
import { type KeyboardEvent, type PointerEvent, useEffect, useMemo, useRef, useState } from "react";

import { Button, DrawerHeader, Input, Select } from "@/components/ui";
import type { ImportSheet } from "@/lib/api/schemas";
import { cn } from "@/lib/cn";

import {
  addWall,
  addWindow,
  type Area,
  type EditableReading,
  type Facade,
  type Handle,
  moveHandle,
  moveOpening,
  hasShutters,
  openingKind,
  type OpeningKind,
  removeShape,
  type RoofChoice,
  roofChoice,
  setOpeningKind,
  setShutters,
  setRoof,
  setStoreys,
  setWallOf,
  type Shape,
  shapesOf,
  volumesOf,
  wallOf,
} from "../marks-edit";
import {
  addPart,
  canAdd,
  canRemove,
  isPlaced,
  measureAgain,
  movePart,
  type PartKind,
  type PartProblem,
  partProblems,
  partsOf,
  removePart,
  resizePart,
  SIDE,
  sizePart,
} from "../parts-edit";
import { HousePlan, type PlanMove } from "./HousePlan";

const WHOLE: Area = { x0: 0, y0: 0, x1: 1, y1: 1 };
const STROKE: Record<Shape["kind"], string> = {
  wall: "stroke-accent",
  roof: "stroke-amber-500",
  opening: "stroke-green-500",
};
const HANDLE_FILL: Record<Shape["kind"], string> = {
  wall: "fill-accent",
  roof: "fill-amber-500",
  opening: "fill-green-500",
};
const KINDS: { value: OpeningKind; label: string }[] = [
  { value: "window", label: "Window" },
  { value: "glass_door", label: "Glass door" },
  { value: "entrance", label: "Front door" },
  { value: "garage_door", label: "Garage door" },
];
const FACADES: { value: Facade; label: string }[] = [
  { value: "front", label: "Front" },
  { value: "rear", label: "Back" },
  { value: "left", label: "Left side" },
  { value: "right", label: "Right side" },
];

/** Each roof as a small picture of the house seen from the street. */
const ROOFS: { value: RoofChoice; label: string; path: string }[] = [
  { value: "flat", label: "Flat", path: "M4 12H36V28H4ZM2 12H38" },
  {
    value: "gable_along",
    label: "Gable, slope to the street",
    path: "M4 16V28H36V16M2 16L6 6H34L38 16Z",
  },
  {
    value: "gable_across",
    label: "Gable, triangle to the street",
    path: "M6 16V28H34V16M3 18L20 4L37 18",
  },
  { value: "hip", label: "Hip", path: "M4 16V28H36V16M2 16L12 6H28L38 16Z" },
  { value: "shed", label: "One slope", path: "M4 18V28H36V8M2 19L38 7" },
];

const PARTS: { value: PartKind; label: string }[] = [
  { value: "garage", label: "Garage" },
  { value: "wing", label: "Wing" },
  { value: "upper", label: "Room on top" },
];
const PROBLEM: Record<PartProblem["why"], string> = {
  loose: "does not touch the rest of the house. Move it against a wall.",
  floating: "has nothing under it. Move it over a lower part.",
  inside: "stands inside another part. Move it out.",
  garage_up: "is a garage and must stand on the ground.",
};

type Drag = { shape: string; handle: string | null; x: number; y: number };

/**
 * The scanner's lines on the photo, to put right by hand (docs/plan-import.md §6.19): drag wall
 * corners, windows and roof lines, add, remove, move and resize the parts of the house on its plan
 * (§6.20), choose each part's roof and floors, then rebuild. Nothing is sent to an AI; the server checks the corrected reading like any other.
 */
export function PhotoEditor({
  image,
  sheet,
  reading: initial,
  busy,
  error,
  onBuild,
  onClose,
}: {
  /** Object URL of the uploaded picture. */
  image: string;
  sheet: ImportSheet;
  reading: EditableReading;
  busy: boolean;
  /** Why the last rebuild failed. */
  error: string | null;
  onBuild: (reading: EditableReading) => void;
  onClose: () => void;
}) {
  const [history, setHistory] = useState<EditableReading[]>([initial]);
  // The reading while a handle is dragged; one drag is one step of the history.
  const [live, setLive] = useState<EditableReading | null>(null);
  const committed = history[history.length - 1] ?? initial;
  const reading = live ?? committed;
  const shapes = useMemo(() => shapesOf(reading), [reading]);
  const volumes = volumesOf(reading);
  const built = useMemo(
    () => new Map((sheet.building.shell?.volumes ?? []).map(({ key, ...rect }) => [key, rect])),
    [sheet.building.shell],
  );
  const parts = partsOf(reading, built);
  const problems = isPlaced(reading) ? partProblems(parts) : [];
  const [partKey, setPartKey] = useState<string | null>(null);

  const views = useMemo(
    () =>
      sheet.views.filter(
        (v) =>
          v.main_building &&
          ["render", "elevation"].includes(v.kind) &&
          !/aerial|top|bird|roof/i.test(v.title ?? ""), // no walls to correct from above
      ),
    [sheet.views],
  );
  const [viewRef, setViewRef] = useState(() => firstMarked(views, shapes));
  const area = views.length > 1 ? (views.find((v) => v.ref === viewRef)?.box ?? WHOLE) : WHOLE;

  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = shapes.find((s) => s.id === selectedId) ?? null;
  const wall = selected ? wallOf(reading, selected) : null;

  const [size, setSize] = useState<{ w: number; h: number } | null>(null);
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<Drag | null>(null);
  const root = useRef<HTMLDialogElement>(null);
  // A native modal: above everything, keyboard focus stays inside, Escape closes it.
  useEffect(() => {
    const dialog = root.current;
    if (!dialog || dialog.open) return;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
  }, []);

  const commit = (next: EditableReading) => {
    if (next !== committed) setHistory((h) => [...h, next]);
    setLive(null);
  };
  const undo = () => {
    setLive(null);
    setHistory((h) => (h.length > 1 ? h.slice(0, -1) : h));
  };

  /** The pointer in fractions of the picture. */
  const at = (e: PointerEvent): { x: number; y: number } | null => {
    const matrix = svg.current?.getScreenCTM();
    if (!matrix || !size) return null;
    const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(matrix.inverse());
    return { x: p.x / size.w, y: p.y / size.h };
  };
  const start = (e: PointerEvent, shape: Shape, handle: Handle | null) => {
    const p = at(e);
    e.stopPropagation();
    setSelectedId(shape.id);
    if (!p || (!handle && shape.kind !== "opening")) return;
    svg.current?.setPointerCapture(e.pointerId);
    drag.current = { shape: shape.id, handle: handle?.id ?? null, ...p };
  };
  const move = (e: PointerEvent) => {
    const d = drag.current;
    const p = at(e);
    if (!d || !p) return;
    // Always from the committed reading, so a refused step does not stick.
    const shape = shapesOf(committed).find((s) => s.id === d.shape);
    if (!shape) return;
    const handle = shape.handles.find((h) => h.id === d.handle);
    const next = handle
      ? moveHandle(committed, shape, handle, handle.x + p.x - d.x, handle.y + p.y - d.y)
      : moveOpening(committed, shape, p.x - d.x, p.y - d.y);
    if (next !== committed) setLive(next);
  };
  const end = () => {
    if (drag.current && live) commit(live);
    drag.current = null;
  };
  const nudge = (e: KeyboardEvent, shape: Shape, handle: Handle) => {
    const step = e.shiftKey ? 0.01 : 0.002;
    const [dx, dy] =
      { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[
        e.key
      ] ?? [];
    if (dx === undefined || dy === undefined) return;
    e.preventDefault();
    commit(moveHandle(committed, shape, handle, handle.x + dx, handle.y + dy));
  };
  const remove = () => {
    if (!selected) return;
    commit(removeShape(committed, selected));
    setSelectedId(null);
  };
  const moved = (m: PlanMove, snap: boolean) =>
    m.corner
      ? resizePart(committed, built, m.key, m.corner, m.x, m.y, { snap })
      : movePart(committed, built, m.key, m.dx, m.dy, { snap });
  const add = (kind: PartKind) => {
    const added = addPart(committed, built, kind);
    if (!added) return;
    commit(added.reading);
    setPartKey(added.key);
  };
  const removeKey = (key: string) => {
    commit(removePart(committed, built, key));
    setPartKey(null);
    setSelectedId(null);
  };
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === "z" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      undo();
    } else if (e.key === "Delete" && selected) {
      remove();
    }
  };

  const box = size && {
    x: area.x0 * size.w,
    y: area.y0 * size.h,
    w: (area.x1 - area.x0) * size.w,
    h: (area.y1 - area.y0) * size.h,
  };
  const r = box ? box.w / 90 : 1;
  const visible = shapes.filter((s) => s.points.some(([x, y]) => inside(area, x, y)));

  return (
    <dialog
      ref={root}
      aria-label="Correct the photo"
      onKeyDown={onKeyDown}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      className="fixed inset-0 m-0 flex h-dvh max-h-none w-screen max-w-none flex-col bg-surface text-fg"
    >
      <DrawerHeader
        title="Correct the photo"
        description="Drag the dots onto the real corners of the walls and windows. Then rebuild the house."
        onClose={onClose}
      />
      <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-2 bg-bg-subtle p-3">
          {views.length > 1 && (
            <div className="flex flex-wrap gap-1.5" role="group" aria-label="Views">
              {views.map((v) => (
                <Button
                  key={v.ref}
                  size="sm"
                  variant={v.ref === viewRef ? "primary" : "outline"}
                  aria-pressed={v.ref === viewRef}
                  onClick={() => {
                    setViewRef(v.ref);
                    setSelectedId(null);
                  }}
                >
                  {v.title ?? v.ref}
                </Button>
              ))}
            </div>
          )}
          {/* Measures the picture; the drawing below shows it. */}
          {/* eslint-disable-next-line @next/next/no-img-element -- a local object URL */}
          <img
            src={image}
            alt=""
            className="hidden"
            onLoad={(e) =>
              setSize({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight })
            }
          />
          {size && box && (
            <svg
              ref={svg}
              viewBox={`${box.x} ${box.y} ${box.w} ${box.h}`}
              className="min-h-0 w-full flex-1 touch-none select-none"
              role="group"
              aria-label="Photo with the scanner's lines"
              onPointerDown={() => setSelectedId(null)}
              onPointerMove={move}
              onPointerUp={end}
              onPointerCancel={end}
            >
              <image href={image} width={size.w} height={size.h} />
              {visible.map((s) => (
                <polygon
                  key={s.id}
                  points={s.points.map(([x, y]) => `${x * size.w},${y * size.h}`).join(" ")}
                  className={cn(
                    STROKE[s.kind],
                    s.kind === "opening" ? "cursor-move" : "cursor-pointer",
                  )}
                  fill="transparent"
                  strokeWidth={s.id === selectedId ? 4 : 2}
                  vectorEffect="non-scaling-stroke"
                  onPointerDown={(e) => start(e, s, null)}
                />
              ))}
              {visible
                .filter((s) => s.id === selectedId || (s.kind !== "opening" && !selected))
                .flatMap((s) =>
                  s.handles.map((h) => (
                    <circle
                      key={h.id}
                      cx={h.x * size.w}
                      cy={h.y * size.h}
                      r={s.kind === "opening" ? r * 0.8 : r}
                      role="button"
                      tabIndex={0}
                      aria-label={h.label}
                      className={cn(
                        HANDLE_FILL[s.kind],
                        "cursor-grab stroke-white outline-none focus-visible:stroke-fg",
                      )}
                      strokeWidth={2}
                      vectorEffect="non-scaling-stroke"
                      onPointerDown={(e) => start(e, s, h)}
                      onFocus={() => setSelectedId(s.id)}
                      onKeyDown={(e) => nudge(e, s, h)}
                    />
                  )),
                )}
            </svg>
          )}
        </div>

        <aside
          aria-label="Corrections"
          className="flex w-full shrink-0 flex-col gap-4 overflow-y-auto border-t border-line p-4 lg:w-80 lg:border-l lg:border-t-0"
        >
          <section className="flex flex-col gap-2" aria-label="Selected line">
            <h3 className="text-sm font-medium text-fg">
              {selected ? capital(selected.label) : "Nothing selected"}
            </h3>
            {!selected && (
              <p className="text-xs text-fg-muted">
                Click a wall (blue), a roof line (orange) or a window (green) on the photo.
              </p>
            )}
            {selected && wall && (
              <div className="grid grid-cols-2 gap-2">
                <label className="flex flex-col gap-1 text-xs text-fg-muted">
                  Part of the house
                  <Select
                    value={wall.volume}
                    onChange={(e) =>
                      commit(setWallOf(committed, selected, { volume: e.target.value }))
                    }
                  >
                    {volumes.map((v) => (
                      <option key={v.key} value={v.key}>
                        {partName(v.key)}
                      </option>
                    ))}
                  </Select>
                </label>
                <label className="flex flex-col gap-1 text-xs text-fg-muted">
                  Side
                  <Select
                    value={wall.facade}
                    onChange={(e) =>
                      commit(setWallOf(committed, selected, { facade: e.target.value as Facade }))
                    }
                  >
                    {FACADES.map((f) => (
                      <option key={f.value} value={f.value}>
                        {f.label}
                      </option>
                    ))}
                  </Select>
                </label>
              </div>
            )}
            {selected?.kind === "opening" && (
              <label className="flex flex-col gap-1 text-xs text-fg-muted">
                This is a
                <Select
                  value={openingKind(reading, selected)}
                  onChange={(e) =>
                    commit(setOpeningKind(committed, selected, e.target.value as OpeningKind))
                  }
                >
                  {KINDS.map((k) => (
                    <option key={k.value} value={k.value}>
                      {k.label}
                    </option>
                  ))}
                </Select>
              </label>
            )}
            {selected?.kind === "opening" &&
              ["window", "glass_door"].includes(openingKind(reading, selected)) && (
                <label className="flex items-center gap-2 text-sm text-fg">
                  <input
                    type="checkbox"
                    checked={hasShutters(reading, selected)}
                    onChange={(e) => commit(setShutters(committed, selected, e.target.checked))}
                  />
                  Shutters beside it
                </label>
              )}
            <div className="flex flex-wrap gap-2">
              {selected?.owner && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => commit(addWindow(committed, selected))}
                >
                  <Plus className="size-4" aria-hidden />
                  Add a window
                </Button>
              )}
              {selected && (
                <Button size="sm" variant="outline" onClick={remove}>
                  <Trash2 className="size-4" aria-hidden />
                  Remove
                </Button>
              )}
              {!selected && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() =>
                    commit(addWall(committed, volumes[0]?.key ?? "main", "front", area))
                  }
                >
                  <Plus className="size-4" aria-hidden />
                  Add a wall
                </Button>
              )}
            </div>
          </section>

          <section
            className="flex flex-col gap-2 border-t border-line pt-3"
            aria-label="Parts of the house"
          >
            <h3 className="text-sm font-medium text-fg">Parts of the house, from above</h3>
            <HousePlan
              parts={parts}
              start={partsOf(committed, built)}
              selected={partKey}
              wrong={new Set(problems.map((p) => p.key))}
              nameOf={partName}
              onSelect={setPartKey}
              onMove={(m) => setLive(moved(m, true))}
              onEnd={() => live && commit(live)}
              onNudge={(m) => commit(moved(m, false))}
              onRemove={removeKey}
            />
            <div className="flex flex-wrap gap-2" role="group" aria-label="Add a part">
              {PARTS.map((p) => (
                <Button
                  key={p.value}
                  size="sm"
                  variant="outline"
                  disabled={!canAdd(committed, built, p.value)}
                  onClick={() => add(p.value)}
                >
                  <Plus className="size-4" aria-hidden />
                  {p.label}
                </Button>
              ))}
            </div>
            {problems.length > 0 && (
              <ul role="alert" className="text-xs text-red-600 dark:text-red-400">
                {problems.map((p) => (
                  <li key={`${p.key} ${p.why}`}>
                    {partName(p.key)} {PROBLEM[p.why]}
                  </li>
                ))}
              </ul>
            )}
            {isPlaced(reading) ? (
              <div className="flex flex-col items-start gap-1.5">
                <p className="text-xs text-fg-muted">
                  You set these sizes, so they are no longer measured on the photo.
                </p>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => commit(measureAgain(committed, initial))}
                >
                  Measure on the photo again
                </Button>
              </div>
            ) : (
              <p className="text-xs text-fg-muted">
                Drag a part to move it, or its corners to resize it.
              </p>
            )}
          </section>

          {parts.map((v) => (
            <section
              key={v.key}
              className="flex flex-col gap-2 border-t border-line pt-3"
              aria-label={partName(v.key)}
            >
              <div className="flex items-center justify-between gap-2">
                <h3 className="text-sm font-medium text-fg">{partName(v.key)}</h3>
                <label className="flex items-center gap-1.5 text-xs text-fg-muted">
                  Floors
                  <Select
                    value={String(v.storeys)}
                    onChange={(e) => commit(setStoreys(committed, v.key, Number(e.target.value)))}
                  >
                    {[1, 2, 3].slice(0, 3 - v.base_storey).map((s) => (
                      <option key={s} value={s}>
                        {s}
                      </option>
                    ))}
                  </Select>
                </label>
              </div>
              <div className="flex items-end gap-2">
                {(["width_m", "depth_m"] as const).map((side) => (
                  <label key={side} className="flex flex-1 flex-col gap-1 text-xs text-fg-muted">
                    {side === "width_m" ? "Width (m)" : "Depth (m)"}
                    <Input
                      // A new size from the plan starts the field again.
                      key={v[side]}
                      type="number"
                      min={SIDE.min}
                      max={SIDE.max}
                      step={0.1}
                      defaultValue={v[side].toFixed(1)}
                      onFocus={() => setPartKey(v.key)}
                      onKeyDown={(e) => e.key === "Enter" && e.currentTarget.blur()}
                      onBlur={(e) => {
                        const typed = e.currentTarget.valueAsNumber;
                        if (!Number.isFinite(typed)) e.currentTarget.value = v[side].toFixed(1);
                        else if (Math.abs(typed - v[side]) >= 0.05)
                          commit(sizePart(committed, built, v.key, { [side]: typed }));
                      }}
                    />
                  </label>
                ))}
                {canRemove(committed, v.key) && (
                  <Button
                    size="sm"
                    variant="outline"
                    aria-label={`Remove ${partName(v.key)}`}
                    onClick={() => removeKey(v.key)}
                  >
                    <Trash2 className="size-4" aria-hidden />
                  </Button>
                )}
              </div>
              <div className="grid grid-cols-5 gap-1.5" role="group" aria-label="Roof">
                {ROOFS.map((roof) => {
                  const on = roofChoice(v) === roof.value;
                  return (
                    <button
                      key={roof.value}
                      type="button"
                      title={roof.label}
                      aria-label={roof.label}
                      aria-pressed={on}
                      onClick={() => !on && commit(setRoof(committed, v.key, roof.value))}
                      className={cn(
                        "rounded-lg border p-1 transition-colors",
                        on
                          ? "border-accent bg-accent-soft text-accent-text"
                          : "border-line text-fg-muted hover:border-line-strong",
                      )}
                    >
                      <svg viewBox="0 0 40 32" className="w-full" aria-hidden>
                        <path
                          d={roof.path}
                          fill="none"
                          stroke="currentColor"
                          strokeWidth={2}
                          strokeLinejoin="round"
                          strokeLinecap="round"
                        />
                      </svg>
                    </button>
                  );
                })}
              </div>
            </section>
          ))}
        </aside>
      </div>
      <div className="flex flex-wrap items-center gap-2 border-t border-line px-4 py-3">
        <Button variant="outline" onClick={undo} disabled={history.length < 2}>
          <Undo2 className="size-4" aria-hidden />
          Undo
        </Button>
        <Button
          variant="outline"
          onClick={() => {
            setLive(null);
            setHistory([initial]);
            setSelectedId(null);
          }}
          disabled={history.length < 2}
        >
          <RotateCcw className="size-4" aria-hidden />
          Start over
        </Button>
        {error && (
          <p role="alert" className="text-sm text-red-600 dark:text-red-400">
            {error}
          </p>
        )}
        <Button
          variant="primary"
          className="ml-auto"
          loading={busy}
          disabled={history.length < 2 || problems.length > 0}
          onClick={() => onBuild(committed)}
        >
          Rebuild the house
        </Button>
      </div>
    </dialog>
  );
}

function inside(a: Area, x: number, y: number): boolean {
  return x >= a.x0 && x <= a.x1 && y >= a.y0 && y <= a.y1;
}

function firstMarked(views: ImportSheet["views"], shapes: Shape[]): string | null {
  const marked = views.find((v) =>
    shapes.some((s) => s.points.every(([x, y]) => inside(v.box, x, y))),
  );
  return (marked ?? views[0])?.ref ?? null;
}

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function partName(key: string): string {
  if (key === "main") return "Main house";
  return capital(key.replaceAll("_", " ").replace(/^upper(?= \d+$|$)/, "room on top"));
}
