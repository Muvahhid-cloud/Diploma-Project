"use client";

import { useThree } from "@react-three/fiber";
import { useEffect } from "react";
import { type PerspectiveCamera, Vector2 } from "three";

import { useViewerStore } from "@/stores/viewer-store";

/**
 * Registers `exportImage` in the viewer store: renders the current view once at the asked size
 * (e.g. 3840 x 2160) into the canvas, reads it back as a PNG and restores the canvas. The
 * BuildingModel and the camera pose are unchanged; only the drawing buffer size changes for
 * one frame. Post effects are not part of the still (the plain renderer draws it).
 */
export function ImageExporter() {
  const gl = useThree((s) => s.gl);
  const scene = useThree((s) => s.scene);
  const camera = useThree((s) => s.camera);
  const setExportImage = useViewerStore((s) => s.setExportImage);

  useEffect(() => {
    setExportImage(async (width, height) => {
      const size = gl.getSize(new Vector2());
      const ratio = gl.getPixelRatio();
      const perspective = (camera as PerspectiveCamera).isPerspectiveCamera
        ? (camera as PerspectiveCamera)
        : null;
      const aspect = perspective?.aspect;
      try {
        gl.setPixelRatio(1);
        gl.setSize(width, height, false);
        if (perspective) {
          perspective.aspect = width / height;
          perspective.updateProjectionMatrix();
        }
        gl.render(scene, camera);
        return await new Promise<Blob | null>((resolve) =>
          gl.domElement.toBlob((b) => resolve(b), "image/png"),
        );
      } finally {
        gl.setPixelRatio(ratio);
        gl.setSize(size.x, size.y, false);
        if (perspective && aspect !== undefined) {
          perspective.aspect = aspect;
          perspective.updateProjectionMatrix();
        }
        gl.render(scene, camera);
      }
    });
    return () => setExportImage(null);
  }, [gl, scene, camera, setExportImage]);
  return null;
}
