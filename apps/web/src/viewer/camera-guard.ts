// Last line of defence before every render: a camera with a non-finite position, rotation or
// orbit target (NaN from any writer — presets, the construction orbit, controls) would turn the
// clipping-plane uniforms into NaN, and three.js then throws inside its uniform upload
// ("firstElem.toArray is not a function"). The guard restores the last good pose instead.
import type { Quaternion, Vector3 } from "three";

const finite3 = (v: Vector3) =>
  Number.isFinite(v.x) && Number.isFinite(v.y) && Number.isFinite(v.z);
const finite4 = (q: Quaternion) => finite3(q as unknown as Vector3) && Number.isFinite(q.w);

export interface GuardedCamera {
  position: Vector3;
  quaternion: Quaternion;
  updateMatrixWorld: (force?: boolean) => void;
}

export interface CameraMemory {
  position: Vector3;
  quaternion: Quaternion;
  target: Vector3;
  stored: boolean;
}

/**
 * Remembers a good pose, or restores the last good one. Returns `"restored"` when it had to
 * repair the camera (the caller may warn once), `"ok"` otherwise. Before the first good pose
 * there is nothing to restore (`"unknown"`).
 */
export function guardCamera(
  camera: GuardedCamera,
  target: Vector3 | null,
  memory: CameraMemory,
): "ok" | "restored" | "unknown" {
  const good =
    finite3(camera.position) && finite4(camera.quaternion) && (!target || finite3(target));
  if (good) {
    memory.position.copy(camera.position);
    memory.quaternion.copy(camera.quaternion);
    if (target) memory.target.copy(target);
    memory.stored = true;
    return "ok";
  }
  if (!memory.stored) return "unknown";
  camera.position.copy(memory.position);
  camera.quaternion.copy(memory.quaternion);
  if (target) target.copy(memory.target);
  camera.updateMatrixWorld(true);
  return "restored";
}
