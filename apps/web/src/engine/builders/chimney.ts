import { elementMatrix } from "../math/transform";
import { coloredMaterialKey } from "../materials/material-cache";
import type { Chimney } from "../model/types";
import { contentKey, part } from "./common";
import { assertDimensions, type BuildContext, type RenderDescriptor } from "./types";

/** Cap slab: overhangs the stack on every side, this thick. */
export const CAP_OVERHANG = 0.06;
export const CAP_THICKNESS = 0.08;
const CAP_MATERIAL = "roof_trim";

/** Chimney stack (schema 1.4.0): masonry from the base up, a metal cap on top. */
export function buildChimney(chimney: Chimney, ctx: BuildContext): RenderDescriptor[] {
  assertDimensions(chimney);
  const { width: W, depth: D, height: H } = chimney.dimensions;
  const masonry = coloredMaterialKey(
    chimney.material_id ?? "__missing__",
    chimney.properties.finish_color,
  );
  const matrix = elementMatrix(chimney, ctx.index);
  const key = contentKey("chimney", chimney.dimensions, chimney.properties, masonry);
  return part(ctx, chimney, "body", key, matrix, (mb) => {
    mb.box([W, D, H - CAP_THICKNESS], [0, 0, (H - CAP_THICKNESS) / 2], masonry);
    const c = 2 * CAP_OVERHANG;
    mb.box([W + c, D + c, CAP_THICKNESS], [0, 0, H - CAP_THICKNESS / 2], CAP_MATERIAL);
  });
}
