import { ScanLine } from "lucide-react";

import { Badge } from "@/components/ui";
import type { ImportSheet } from "@/lib/api/schemas";

type Side = NonNullable<ImportSheet["sides"]>[number];
type Line = NonNullable<ImportSheet["lines"]>[number];

const SIDE: Record<Side["facade"], string> = {
  front: "Front",
  left: "Left side",
  right: "Right side",
  rear: "Back",
};

const BASIS: Record<
  Side["basis"],
  { label: string; tone: "success" | "accent" | "warning" | "neutral" }
> = {
  measured: { label: "Measured", tone: "success" },
  angled: { label: "Seen at an angle", tone: "accent" },
  read: { label: "Read by eye", tone: "accent" },
  guessed: { label: "Guessed", tone: "warning" },
  unknown: { label: "Not seen", tone: "neutral" },
};

const STROKE: Record<Line["kind"], string> = {
  wall: "stroke-accent",
  roof: "stroke-amber-500",
  opening: "stroke-green-500",
};

function count(n: number, one: string): string {
  return `${n} ${one}${n === 1 ? "" : "s"}`;
}

/** What the scanner marked, drawn over the uploaded picture (positions are image fractions). */
export function ScanLines({ lines }: { lines: Line[] }) {
  if (lines.length === 0) return null;
  return (
    <svg
      viewBox="0 0 1 1"
      preserveAspectRatio="none"
      className="pointer-events-none absolute inset-0 h-full w-full"
      role="img"
      aria-label="Walls, roofs, windows and doors found on the picture"
    >
      {lines.map((line, i) => (
        <polygon
          key={i}
          points={line.points.map(([x, y]) => `${x},${y}`).join(" ")}
          className={STROKE[line.kind]}
          fill="none"
          strokeWidth={1.5}
          vectorEffect="non-scaling-stroke"
        />
      ))}
    </svg>
  );
}

/** Each side of the house and how it is known, so a guess is never mistaken for a measurement. */
export function HouseScan({ sides }: { sides: Side[] }) {
  if (sides.length === 0) return null;
  return (
    <div className="rounded-lg border border-line px-3 py-2">
      <div className="mb-1.5 flex items-center gap-1.5 text-2xs uppercase tracking-wider text-fg-subtle">
        <ScanLine size={12} aria-hidden />
        House scan
      </div>
      <ul className="grid grid-cols-2 gap-x-3 gap-y-2" aria-label="Sides of the house">
        {sides.map((s) => (
          <li key={s.facade} className="flex min-w-0 flex-col items-start gap-0.5 text-sm">
            <span className="flex flex-wrap items-center gap-1.5 text-fg">
              {SIDE[s.facade]}
              <Badge tone={BASIS[s.basis].tone}>{BASIS[s.basis].label}</Badge>
            </span>
            <span className="text-xs text-fg-muted">
              {count(s.windows, "window")}, {count(s.doors, "door")}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
