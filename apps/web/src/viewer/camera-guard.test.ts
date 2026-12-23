import { PerspectiveCamera, Quaternion, Vector3 } from "three";
import { describe, expect, it } from "vitest";

import { type CameraMemory, guardCamera } from "./camera-guard";

const memory = (): CameraMemory => ({
  position: new Vector3(),
  quaternion: new Quaternion(),
  target: new Vector3(),
  stored: false,
});

describe("guardCamera (regression: NaN camera crashed the clipped construction render)", () => {
  it("keeps a good pose and remembers it", () => {
    const camera = new PerspectiveCamera();
    camera.position.set(10, 8, 12);
    const target = new Vector3(1, 2, 3);
    const m = memory();
    expect(guardCamera(camera, target, m)).toBe("ok");
    expect(m.stored).toBe(true);
    expect(m.position.toArray()).toEqual([10, 8, 12]);
  });

  it("restores the last good position, rotation and orbit target after a NaN", () => {
    const camera = new PerspectiveCamera();
    camera.position.set(10, 8, 12);
    camera.lookAt(0, 0, 0);
    const target = new Vector3(0, 0, 0);
    const m = memory();
    guardCamera(camera, target, m);
    const goodQuat = camera.quaternion.clone();

    camera.position.set(Number.NaN, 0, 0); // e.g. 0 / 0 somewhere in a camera writer
    camera.quaternion.set(Number.NaN, 0, 0, 1);
    target.set(Number.NaN, 1, 1);
    expect(guardCamera(camera, target, m)).toBe("restored");
    expect(camera.position.toArray()).toEqual([10, 8, 12]);
    expect(camera.quaternion.equals(goodQuat)).toBe(true);
    expect(target.toArray()).toEqual([0, 0, 0]);
    expect(camera.matrixWorldInverse.elements.every(Number.isFinite)).toBe(true);
  });

  it("does nothing before a good pose was ever seen", () => {
    const camera = new PerspectiveCamera();
    camera.position.set(Number.NaN, 0, 0);
    expect(guardCamera(camera, null, memory())).toBe("unknown");
  });
});
