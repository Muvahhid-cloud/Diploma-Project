import { Vector2 } from "three";

import { elementMatrix } from "../math/transform";
import type { Column } from "../model/types";
import { contentKey, part } from "./common";
import { assertDimensions, type BuildContext, type RenderDescriptor } from "./types";

/** Sides of a round column's prism: smooth enough at house scale, still cheap. */
export const ROUND_SIDES = 16;

/** Free-standing post or column (schema 1.4.0): base centre at the origin, rising along +z. */
export function buildColumn(column: Column, ctx: BuildContext): RenderDescriptor[] {
  assertDimensions(column);
  const { width: W, depth: D, height: H } = column.dimensions;
  const material = column.material_id ?? "__missing__";
  const matrix = elementMatrix(column, ctx.index);
  const key = contentKey("column", column.dimensions, column.properties, material);
  return part(ctx, column, "body", key, matrix, (mb) => {
    if (column.properties.shape === "square") {
      mb.box([W, D, H], [0, 0, H / 2], material);
      return;
    }
    const ring = Array.from({ length: ROUND_SIDES }, (_, i) => {
      const a = (2 * Math.PI * i) / ROUND_SIDES;
      return new Vector2((W / 2) * Math.cos(a), (D / 2) * Math.sin(a));
    });
    mb.prism(ring, [], 0, H, { top: material, bottom: material, side: material });
  });
}
