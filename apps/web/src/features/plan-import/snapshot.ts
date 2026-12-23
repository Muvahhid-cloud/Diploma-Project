// N4 step 4 (docs/plan-import.md §6.11): a still of the house an import would build, for the AI
// to compare with the uploaded picture. Built with the same engine as the viewer (buildScene +
// the material library) and rendered once, offscreen, from the front-left corner — the entrance
// side is the model's -y — then every GPU resource is released. Never changes the model.
import {
  AmbientLight,
  Box3,
  Color,
  DirectionalLight,
  Group,
  HemisphereLight,
  Mesh,
  PerspectiveCamera,
  Scene,
  Vector3,
  WebGLRenderer,
} from "three";

import { materialCache } from "@/engine/materials/material-cache";
import { parseBuildingModel } from "@/engine/model/parse";
import { buildScene, disposeScene } from "@/engine/scene/build-scene";

export const SNAPSHOT_SIZE = { width: 1024, height: 640 } as const;

/** PNG of `model` (a BuildingModel document) seen from the front-left corner. */
export async function snapshotModel(model: unknown): Promise<Blob> {
  const graph = buildScene(parseBuildingModel(model));
  const scene = new Scene();
  scene.background = new Color("#dfe7ef");
  const root = new Group();
  root.rotation.x = -Math.PI / 2; // model Z-up -> three Y-up (as the viewer's ModelRoot)
  for (const d of graph.descriptors) {
    const mesh = new Mesh(
      d.geometry,
      d.materials.map((id) => materialCache.get(id)),
    );
    mesh.matrixAutoUpdate = false;
    mesh.matrix.copy(d.matrix);
    root.add(mesh);
  }
  scene.add(root);
  scene.add(new HemisphereLight("#ffffff", "#9aa39a", 1.4));
  scene.add(new AmbientLight("#ffffff", 0.35));
  const sun = new DirectionalLight("#ffffff", 2.2);
  sun.position.set(-30, 40, 30);
  scene.add(sun);

  root.updateMatrixWorld(true);
  const box = new Box3().setFromObject(root);
  const center = box.getCenter(new Vector3());
  const size = box.getSize(new Vector3()).length();
  const camera = new PerspectiveCamera(35, SNAPSHOT_SIZE.width / SNAPSHOT_SIZE.height, 0.1, 500);
  // World +z is the model's -y (the front): stand in front and to the left, a little above.
  camera.position.set(center.x - 0.75 * size, center.y + 0.45 * size, center.z + 1.05 * size);
  camera.lookAt(center);

  const canvas = document.createElement("canvas");
  const renderer = new WebGLRenderer({ canvas, antialias: true, preserveDrawingBuffer: true });
  try {
    renderer.setSize(SNAPSHOT_SIZE.width, SNAPSHOT_SIZE.height, false);
    renderer.render(scene, camera);
    const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
    if (!blob) throw new Error("The 3D snapshot could not be made.");
    return blob;
  } finally {
    renderer.dispose();
    disposeScene(graph);
  }
}
