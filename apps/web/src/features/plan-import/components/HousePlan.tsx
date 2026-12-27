"use client";

import { type KeyboardEvent, type PointerEvent, useRef } from "react";

import { cn } from "@/lib/cn";

import type { Corner, Part, Rect } from "../parts-edit";

const CORNERS: Corner[] = ["front left", "front right", "back left", "back right"];
const cornerAt = (p: Rect, corner: Corner) => ({
  x: corner.endsWith("left") ? p.x_m : p.x_m + p.width_m,
  y: corner.startsWith("front") ? p.y_m : p.y_m + p.depth_m,
});

export type PlanMove =
  | { key: string; corner: null; dx: number; dy: number }
  | { key: string; corner: Corner; x: number; y: number };

/**
 * The parts of the house from above, the street at the bottom: drag a part to move it, a corner
 * to resize it. Reports every step from where the drag began; the owner applies and keeps it.
 */
export function HousePlan({
  parts,
  start,
  selected,
  wrong,
  nameOf,
  onSelect,
  onMove,
  onEnd,
  onNudge,
  onRemove,
}: {
  parts: Part[];
  /** The parts before the current drag: they also set the frame, so it holds still. */
  start: Part[];
  selected: string | null;
  /** Parts that cannot be built where they stand. */
  wrong: ReadonlySet<string>;
  nameOf: (key: string) => string;
  onSelect: (key: string) => void;
  onMove: (move: PlanMove) => void;
  onEnd: () => void;
  /** One step with the arrow keys, in metres. */
  onNudge: (move: PlanMove) => void;
  onRemove: (key: string) => void;
}) {
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<{ key: string; corner: Corner | null; x: number; y: number } | null>(null);

  const x0 = Math.min(...start.map((p) => p.x_m));
  const x1 = Math.max(...start.map((p) => p.x_m + p.width_m));
  const y0 = Math.min(...start.map((p) => p.y_m));
  const y1 = Math.max(...start.map((p) => p.y_m + p.depth_m));
  const margin = Math.max(x1 - x0, y1 - y0) * 0.3;
  const w = x1 - x0 + 2 * margin;
  const h = y1 - y0 + 2 * margin;
  const text = w / 24;

  const at = (e: PointerEvent) => {
    const matrix = svg.current?.getScreenCTM();
    if (!matrix) return null;
    const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(matrix.inverse());
    return { x: p.x, y: -p.y };
  };
  const begin = (e: PointerEvent, key: string, corner: Corner | null) => {
    const p = at(e);
    onSelect(key);
    if (!p) return;
    svg.current?.setPointerCapture(e.pointerId);
    drag.current = { key, corner, ...p };
  };
  const move = (e: PointerEvent) => {
    const d = drag.current;
    const p = at(e);
    if (!d || !p) return;
    const [dx, dy] = [p.x - d.x, p.y - d.y];
    const from = start.find((q) => q.key === d.key);
    if (!d.corner) onMove({ key: d.key, corner: null, dx, dy });
    else if (from) {
      const c = cornerAt(from, d.corner);
      onMove({ key: d.key, corner: d.corner, x: c.x + dx, y: c.y + dy });
    }
  };
  const end = () => {
    if (drag.current) onEnd();
    drag.current = null;
  };
  const keys = (e: KeyboardEvent, part: Part, corner: Corner | null) => {
    const step = e.shiftKey ? 1 : 0.1;
    const [dx, dy] =
      { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] }[
        e.key
      ] ?? [];
    if (e.key === "Delete") {
      e.stopPropagation();
      onRemove(part.key);
    }
    if (dx === undefined || dy === undefined) return;
    e.preventDefault();
    if (!corner) onNudge({ key: part.key, corner, dx, dy });
    else {
      const c = cornerAt(part, corner);
      onNudge({ key: part.key, corner, x: c.x + dx, y: c.y + dy });
    }
  };

  // Lower parts first, so a part on top of another can be picked.
  const drawn = [...parts].sort((a, b) => a.base_storey - b.base_storey);
  const chosen = parts.find((p) => p.key === selected);
  return (
    <svg
      ref={svg}
      viewBox={`${x0 - margin} ${-(y1 + margin)} ${w} ${h}`}
      className="max-h-64 w-full touch-none select-none rounded-lg border border-line bg-bg-subtle"
      role="group"
      aria-label="The house from above"
      onPointerMove={move}
      onPointerUp={end}
      onPointerCancel={end}
    >
      {drawn.map((p) => (
        <g key={p.key}>
          <rect
            x={p.x_m}
            y={-(p.y_m + p.depth_m)}
            width={p.width_m}
            height={p.depth_m}
            role="button"
            tabIndex={0}
            aria-pressed={p.key === selected}
            aria-label={`${nameOf(p.key)}, ${p.width_m.toFixed(1)} by ${p.depth_m.toFixed(1)} metres`}
            className={cn(
              "cursor-move outline-none focus-visible:stroke-fg",
              p.key === selected ? "fill-accent-soft" : "fill-surface",
              wrong.has(p.key) ? "stroke-red-500" : "stroke-accent",
            )}
            fillOpacity={p.base_storey > 0 ? 0.6 : 1}
            strokeDasharray={p.base_storey > 0 ? "5 3" : undefined}
            strokeWidth={p.key === selected ? 3 : 1.5}
            vectorEffect="non-scaling-stroke"
            onPointerDown={(e) => begin(e, p.key, null)}
            onFocus={() => onSelect(p.key)}
            onKeyDown={(e) => keys(e, p, null)}
          />
          <text
            x={p.x_m + p.width_m / 2}
            // A part on top of another is named at its back, the one below at its front.
            y={-(p.y_m + p.depth_m * (p.base_storey > 0 ? 0.75 : 0.4))}
            textAnchor="middle"
            fontSize={Math.min(text, (1.6 * p.width_m) / nameOf(p.key).length)}
            className="pointer-events-none fill-fg"
            aria-hidden
          >
            {nameOf(p.key)}
          </text>
        </g>
      ))}
      <text
        x={(x0 + x1) / 2}
        y={-(y0 - margin * 0.6)}
        textAnchor="middle"
        fontSize={text}
        className="fill-fg-muted"
      >
        Street
      </text>
      {chosen &&
        CORNERS.map((corner) => {
          const c = cornerAt(chosen, corner);
          return (
            <circle
              key={corner}
              cx={c.x}
              cy={-c.y}
              r={w / 60}
              role="button"
              tabIndex={0}
              aria-label={`${nameOf(chosen.key)}: ${corner} corner`}
              className="cursor-grab fill-accent stroke-white outline-none focus-visible:stroke-fg"
              strokeWidth={2}
              vectorEffect="non-scaling-stroke"
              onPointerDown={(e) => begin(e, chosen.key, corner)}
              onKeyDown={(e) => keys(e, chosen, corner)}
            />
          );
        })}
    </svg>
  );
}
