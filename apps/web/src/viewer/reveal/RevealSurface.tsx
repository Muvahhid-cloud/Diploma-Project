"use client";

import { type ReactNode, useEffect, useRef } from "react";

import { cn } from "@/lib/cn";
import { useRevealStore } from "@/stores/reveal-store";

import { REVEAL } from "../render-settings";

/**
 * The viewport around the 3D canvas while a design is created or built.
 *
 * - The user can look around while the house is built: the start of a drag or the wheel hands
 *   the camera over (the automatic orbit stops) and the construction keeps running. The events
 *   are only observed (capture phase), so the same gesture already orbits or zooms. Clicks do
 *   not select during the build (parts may still be unbuilt).
 * - Nothing is drawn over the canvas while the house is created: it should feel like the house
 *   is simply being built. Esc still ends the construction at once (animation only; what the
 *   backend reports is shown as it is).
 * - If a stage fails after the house was shown, the canvas fades out; when the fade is over
 *   the machine is idle again and the caller shows the ground (or the previous version).
 */
/** End a running construction now (animation only). */
function skipBuild() {
  const reveal = useRevealStore.getState();
  if (reveal.phase === "assembling") reveal.dispatch({ type: "skip" });
}

export function RevealSurface({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const collapsing = useRevealStore((s) => s.phase === "collapsing");

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    let pressedWhileBuilding = false;
    const assembling = () => useRevealStore.getState().phase === "assembling";
    const takeCamera = () => {
      if (!assembling()) return false;
      useRevealStore.getState().holdCamera();
      return true;
    };
    const onPointerDown = () => {
      pressedWhileBuilding = takeCamera();
    };
    const onWheel = () => {
      takeCamera();
    };
    const onClick = (event: MouseEvent) => {
      if (assembling() || pressedWhileBuilding) event.stopPropagation();
      pressedWhileBuilding = false;
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") skipBuild();
    };
    el.addEventListener("pointerdown", onPointerDown, true);
    el.addEventListener("wheel", onWheel, { capture: true, passive: true });
    el.addEventListener("click", onClick, true);
    window.addEventListener("keydown", onKey, true);
    return () => {
      el.removeEventListener("pointerdown", onPointerDown, true);
      el.removeEventListener("wheel", onWheel, true);
      el.removeEventListener("click", onClick, true);
      window.removeEventListener("keydown", onKey, true);
    };
  }, []);

  // The fade after a failure is the machine's "collapsing" phase; it ends by the clock.
  useEffect(() => {
    if (!collapsing) return;
    const id = window.setTimeout(
      () => useRevealStore.getState().dispatch({ type: "tick", dt: REVEAL.fail.fade }),
      REVEAL.fail.fade * 1000,
    );
    return () => window.clearTimeout(id);
  }, [collapsing]);

  return (
    <div ref={ref} data-reveal-surface className={cn("relative h-full w-full", className)}>
      <div
        className="absolute inset-0 transition-opacity ease-in-out"
        style={{ opacity: collapsing ? 0 : 1, transitionDuration: `${REVEAL.fail.fade}s` }}
      >
        {children}
      </div>
    </div>
  );
}
