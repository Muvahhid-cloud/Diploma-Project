"use client";

import { useThree } from "@react-three/fiber";
import { useEffect } from "react";
import { Quaternion, Vector3 } from "three";

import { type CameraMemory, guardCamera } from "./camera-guard";

/** Checks the camera right before every render of the scene (camera-guard.ts). */
export function CameraGuard() {
  const scene = useThree((s) => s.scene);
  const get = useThree((s) => s.get);

  useEffect(() => {
    const memory: CameraMemory = {
      position: new Vector3(),
      quaternion: new Quaternion(),
      target: new Vector3(),
      stored: false,
    };
    let warned = false;
    const previous = scene.onBeforeRender;
    scene.onBeforeRender = function (this: unknown, ...args) {
      const camera = args[2];
      const controls = get().controls as unknown as { target?: Vector3 } | null;
      if (guardCamera(camera, controls?.target ?? null, memory) === "restored" && !warned) {
        warned = true;
        console.warn("BuildAI viewer: a non-finite camera pose was replaced by the last good one.");
      }
      previous.apply(scene, args);
    };
    return () => {
      scene.onBeforeRender = previous;
    };
  }, [scene, get]);

  return null;
}
