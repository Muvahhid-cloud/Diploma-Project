import { coloredMaterialKey } from "../materials/material-cache";
import { elementMatrix, wallThicknessRange } from "../math/transform";
import { EPS, type Wall } from "../model/types";
import { contentKey, part } from "./common";
import { assertDimensions, type BuildContext, type RenderDescriptor } from "./types";
import { wallPanels } from "./wall-layout";

const MISSING = "__missing__";

/** How far a plinth band stands proud of the wall's outer face (m). */
export const PLINTH_RELIEF = 0.03;

/**
 * Wall = panels around its hosted openings (no CSG). Local frame: u along the axis, v across
 * the thickness (+v = left face), z up. Box faces: ±u ends/reveals use the core material
 * (an exterior wall's own ends its outer finish: they show at corners and dormers), +v the left finish, -v the right finish. A plinth (1.5.0) draws the right (outer) face from
 * the foot up to `plinth_height` in its material, as a band `PLINTH_RELIEF` proud of the face.
 */
export function buildWall(wall: Wall, ctx: BuildContext): RenderDescriptor[] {
  assertDimensions(wall);
  const { length, height } = wall.dimensions;
  const join = ctx.joins.get(wall.id) ?? { start: 0, end: 0 };
  const openings = ctx.index.hostedOpenings.get(wall.id) ?? [];
  const spans = openings.map((o) => ({
    u0: o.position.x,
    u1: o.position.x + o.dimensions.width,
    z0: o.position.z,
    z1: o.position.z + o.dimensions.height,
  }));
  const [v0, v1] = wallThicknessRange(wall);
  const core = wall.material_id ?? MISSING;
  // Face finishes, drawn in their display color when the model sets one (K3 appearance).
  const faces = {
    px: core,
    nx: core,
    py: coloredMaterialKey(
      wall.properties.finish_left_id ?? core,
      wall.properties.finish_left_color,
    ),
    ny: coloredMaterialKey(
      wall.properties.finish_right_id ?? core,
      wall.properties.finish_right_color,
    ),
    pz: core,
    nz: core,
  };
  const [start, end] = [-join.start, length + join.end];
  const outer = wall.properties.wall_kind === "exterior" ? faces.ny : core;
  const plinth = wall.properties.plinth_height ?? 0;
  const band = wall.properties.plinth_material_id ?? core;
  const key = contentKey("wall", wall.dimensions, wall.properties, core, join, spans);
  return part(ctx, wall, "body", key, elementMatrix(wall, ctx.index), (mb) => {
    for (const p of wallPanels(start, end, height, spans)) {
      const ends = {
        px: Math.abs(p.u1 - end) < EPS ? outer : core,
        nx: Math.abs(p.u0 - start) < EPS ? outer : core,
      };
      const split = Math.min(Math.max(plinth, p.z0), p.z1);
      if (split > p.z0) {
        // The part of the panel behind the band (its outer face is the band's material).
        mb.box(
          [p.u1 - p.u0, v1 - v0, split - p.z0],
          [(p.u0 + p.u1) / 2, (v0 + v1) / 2, (p.z0 + split) / 2],
          { ...faces, ...ends, ny: band },
        );
        // The band itself, proud of the outer face.
        mb.box(
          [p.u1 - p.u0, PLINTH_RELIEF, split - p.z0],
          [(p.u0 + p.u1) / 2, v0 - PLINTH_RELIEF / 2, (p.z0 + split) / 2],
          { px: band, nx: band, py: band, ny: band, pz: band, nz: band },
        );
      }
      if (p.z1 > split) {
        mb.box(
          [p.u1 - p.u0, v1 - v0, p.z1 - split],
          [(p.u0 + p.u1) / 2, (v0 + v1) / 2, (split + p.z1) / 2],
          { ...faces, ...ends },
        );
      }
    }
  });
}
