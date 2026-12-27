"use client";

import { useEffect, useMemo } from "react";
import { Matrix4, Object3D } from "three";

import { materialCache } from "@/engine/materials/material-cache";
import { fitToHeight, type ModelEntry, modelsFor } from "@/engine/materials/models";
import { MODEL_ROOT_ROTATION } from "@/engine/math/coords";
import type { SceneGraph } from "@/engine/scene/build-scene";
import {
  buildPondMesh,
  buildSiteMesh,
  GROUND_TOP,
  groundDepth,
  planSite,
  type SitePlant,
} from "@/engine/scene/site";
import { useViewerStore } from "@/stores/viewer-store";

import { ModelInstance } from "./ModelInstance";
import { plantKey, revealTag, SITE_KEY } from "./reveal/gate";
import { DUSK } from "./render-settings";
import { useServedAssets } from "./served-assets";

const NO_RAYCAST = () => undefined;
/** The build reveal shows paving and fence when their pieces have landed (§25). */
const SITE_TAG = revealTag(SITE_KEY);

/**
 * The site around the building (V2, "Site" toggle): paving to the entrance and the garage, a low
 * street fence, trees and shrubs. Environment only — derived from the model by the pure
 * `planSite`, never stored in it, never pickable. Model space (Z-up) like the building, under
 * the same coords.ts root rotation.
 */
export function SiteLayer({ scene }: { scene: SceneGraph }) {
  const show = useViewerStore((s) => s.showSite);
  const sectioned = useViewerStore((s) => s.section.enabled);
  const served = useServedAssets();
  const plan = useMemo(() => planSite(scene.index, scene.bounds), [scene.index, scene.bounds]);
  const depth = useMemo(() => groundDepth(scene.index), [scene.index]);
  const mesh = useMemo(() => buildSiteMesh(plan), [plan]);
  useEffect(() => () => mesh.geometry.dispose(), [mesh]);
  const materials = useMemo(() => mesh.materials.map((id) => materialCache.get(id)), [mesh]);
  const pond = useMemo(() => (plan.pond ? buildPondMesh(plan.pond) : null), [plan]);
  useEffect(() => () => pond?.geometry.dispose(), [pond]);
  const pondMaterials = useMemo(
    () => pond?.materials.map((id) => materialCache.get(id)) ?? [],
    [pond],
  );
  const dusk = useViewerStore((s) => s.dusk);
  // Warm wall washers (site.facade_uplights) light up at dusk: a spot per fixture aimed up
  // the facade it stands in front of. Targets are created once per plan (disposed with it).
  const uplights = useMemo(
    () =>
      plan.uplights.map((u, i) => {
        const target = new Object3D();
        target.position.set(u.x - u.out[0] * 0.6, u.y - u.out[1] * 0.6, 4);
        return { key: `uplight:${i}`, u, target };
      }),
    [plan],
  );

  const plants = useMemo(() => {
    if (!served) return [];
    const pick = (kind: SitePlant["kind"]) => modelsFor(kind).filter((m) => served.has(m.file));
    const trees = pick("tree");
    const bushes = pick("bush");
    const out: { key: string; model: ModelEntry; matrix: Matrix4; revealKey: string }[] = [];
    for (const p of plan.plants) {
      const options = p.kind === "tree" ? trees : bushes;
      if (!options.length) continue;
      const model = options[p.slot % options.length];
      const matrix = new Matrix4()
        .makeTranslation(p.x, p.y, GROUND_TOP)
        .multiply(fitToHeight(model, p.height, p.rotation));
      out.push({ key: `${p.kind}:${p.slot}`, model, matrix, revealKey: plantKey(p.kind, p.slot) });
    }
    return out;
  }, [plan, served]);

  if (!show) return null;
  return (
    <group name="site-root" rotation={MODEL_ROOT_ROTATION}>
      <group position-z={-depth}>
        <mesh
          geometry={mesh.geometry}
          material={materials}
          receiveShadow
          castShadow={!sectioned}
          raycast={NO_RAYCAST}
          userData={SITE_TAG}
          dispose={null}
        />
        {pond && (
          <mesh
            geometry={pond.geometry}
            material={pondMaterials}
            receiveShadow
            raycast={NO_RAYCAST}
            userData={SITE_TAG}
            dispose={null}
          />
        )}
        {dusk &&
          uplights.map(({ key, u, target }) => (
            <group key={key}>
              <primitive object={target} />
              <spotLight
                position={[u.x, u.y, 0.1]}
                target={target}
                color={DUSK.uplight.color}
                intensity={DUSK.uplight.intensity}
                distance={DUSK.uplight.distance}
                angle={DUSK.uplight.angle}
                penumbra={DUSK.uplight.penumbra}
                decay={1.5}
              />
            </group>
          ))}
        {plants.map((p) => (
          <ModelInstance key={p.key} model={p.model} matrix={p.matrix} revealKey={p.revealKey} />
        ))}
      </group>
    </group>
  );
}
