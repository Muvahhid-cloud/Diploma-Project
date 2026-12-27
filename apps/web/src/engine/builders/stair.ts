import { elementMatrix } from "../math/transform";
import type { Stair } from "../model/types";
import { contentKey, part } from "./common";
import { assertDimensions, type BuildContext, type RenderDescriptor } from "./types";

/** Structural thickness under the nosing line, beyond one riser. */
const WAIST = 0.12;

/**
 * Stair side profile in the local (x = run, z = rise) plane: n risers and n-1 treads rising
 * along +x, with a sloped soffit parallel to the pitch line. The last riser lands on the upper
 * floor at (run, rise_total).
 */
export function stairProfile(risers: number, riserH: number, treadD: number): [number, number][] {
  const run = (risers - 1) * treadD;
  const rise = risers * riserH;
  const pts: [number, number][] = [[0, 0]];
  for (let i = 0; i < risers - 1; i++) {
    pts.push([i * treadD, (i + 1) * riserH]);
    pts.push([(i + 1) * treadD, (i + 1) * riserH]);
  }
  pts.push([run, rise]);
  const waist = riserH + WAIST;
  pts.push([run, rise - waist]);
  // Soffit line with the stair's pitch through (run, rise - waist) meets z = 0 here:
  const x0 = Math.max(0, Math.min(treadD, run - ((rise - waist) * treadD) / riserH));
  pts.push([x0, 0]);
  return pts.filter((p, i) => i === 0 || p[0] !== pts[i - 1][0] || p[1] !== pts[i - 1][1]);
}

/** An outside stair (schema 1.7.0) is solid down to the ground; the deck's edge is the last riser. */
function outsideProfile(risers: number, riserH: number, treadD: number): [number, number][] {
  const pts: [number, number][] = [[0, 0]]; // up the steps, down the back
  for (let i = 0; i < risers - 1; i++)
    pts.push([i * treadD, (i + 1) * riserH], [(i + 1) * treadD, (i + 1) * riserH]);
  pts.push([(risers - 1) * treadD, 0]);
  return pts;
}

/** Risers per flight: [n] for a straight stair, [ceil(n/2), floor(n/2)] for a half turn. */
export function flightRisers(stair: Stair): number[] {
  const n = stair.properties.risers;
  return stair.properties.stair_type === "half_turn" ? [Math.ceil(n / 2), Math.floor(n / 2)] : [n];
}

/**
 * Straight flight: the side profile extruded across the stair width (local +y).
 * Half turn (schema 1.5.0): the first flight on y 0..w up to a landing that spans both flights,
 * then the second flight back along -x on y w..2w, arriving beside the start.
 */
export function buildStair(stair: Stair, ctx: BuildContext): RenderDescriptor[] {
  assertDimensions(stair);
  const { riser_height: r, tread_depth: t } = stair.properties;
  const w = stair.dimensions.width;
  const material = stair.material_id ?? "__missing__";
  const key = contentKey("stair", stair.dimensions, stair.properties, material);
  const [n1, n2] = flightRisers(stair);
  return part(ctx, stair, "body", key, elementMatrix(stair, ctx.index), (mb) => {
    if (stair.properties.outside) {
      mb.extrudeXZ(outsideProfile(n1, r, t), 0, w, material);
      return;
    }
    mb.extrudeXZ(stairProfile(n1, r, t), 0, w, material);
    if (n2 === undefined) return;
    const f = (n1 - 1) * t;
    const landing = stair.dimensions.landing_depth ?? w;
    const top = n1 * r;
    const thick = r + WAIST;
    mb.box([landing, 2 * w, thick], [f + landing / 2, w, top - thick / 2], material);
    const second = stairProfile(n2, r, t).map(([x, z]) => [f - x, z + top] as [number, number]);
    mb.extrudeXZ(second, w, 2 * w, material);
  });
}
