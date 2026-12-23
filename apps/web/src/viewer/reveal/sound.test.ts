import { afterEach, describe, expect, it, vi } from "vitest";

import { useRevealStore } from "@/stores/reveal-store";

import { REVEAL } from "../render-settings";
import type { ConstructionStep, StepTiming } from "./order";
import { BuildSoundDriver, BuildSoundPlayer, cueKind } from "./sound";

const step = (id: string, stage: ConstructionStep["stage"]): ConstructionStep => ({
  id,
  stage,
  storey: 0,
  group: 0,
});
const timing = (from: number, end: number, baseZ: number, topZ: number): StepTiming => ({
  start: from - 0.2,
  from,
  end,
  baseZ,
  topZ,
});

const SETTINGS = { tapsPerElement: 4, maxTapsPerSecond: 10 };

describe("BuildSoundDriver", () => {
  const steps = [step("wall", "exterior_wall"), step("win", "opening"), step("roof", "roof")];
  const timings = new Map([
    ["wall", timing(0, 2, 0, 3)],
    ["win", timing(1, 2, 1, 2)],
    ["roof", timing(3, 4, 6, 9)],
  ]);

  it("taps only while elements grow, denser with more of them, capped", () => {
    const driver = new BuildSoundDriver(steps, timings, SETTINGS);
    expect(driver.advance(0, 0)).toEqual([]); // time did not move
    expect(driver.advance(0, 1)).toHaveLength(4); // one wall: 4 taps per second
    expect(driver.advance(1, 2)).toHaveLength(8); // wall + window
    expect(driver.advance(2, 3)).toHaveLength(0); // nothing grows
    const many = new Map([...Array(10).keys()].map((i) => [`w${i}`, timing(0, 1, 0, 3)]));
    const crowd = new BuildSoundDriver(
      [...many.keys()].map((id) => step(id, "interior_wall")),
      many,
      SETTINGS,
    );
    expect(crowd.advance(0, 1)).toHaveLength(10); // capped at maxTapsPerSecond
  });

  it("keeps fractional taps across frames and is deterministic", () => {
    const run = () => {
      const driver = new BuildSoundDriver(steps, timings, SETTINGS);
      const cues = [];
      for (let t = 0; t < 2; t += 1 / 60) cues.push(...driver.advance(t, t + 1 / 60));
      return cues;
    };
    const a = run();
    expect(a.length).toBeGreaterThanOrEqual(11); // ≈ 4/s + 8/s over the second second
    expect(a).toEqual(run());
  });

  it("pitch follows the growing front: higher up the building, higher the tap", () => {
    const driver = new BuildSoundDriver(steps, timings, SETTINGS);
    const low = driver.advance(0, 0.5).map((c) => c.height);
    const roof = driver.advance(3.4, 4).map((c) => c.height);
    expect(Math.max(...low)).toBeLessThan(Math.min(...roof));
    for (const h of [...low, ...roof]) expect(h).toBeGreaterThanOrEqual(0);
    for (const h of [...low, ...roof]) expect(h).toBeLessThanOrEqual(1);
  });

  it("only the house makes sound: the site grows silently", () => {
    const site = new Map([["tree", timing(0, 2, 0, 4)]]);
    const driver = new BuildSoundDriver([step("tree", "site")], site, SETTINGS);
    expect(driver.advance(0, 2)).toEqual([]);
  });

  it("glass snaps for openings, lower snaps for the roof", () => {
    expect(cueKind("opening")).toBe("glass");
    expect(cueKind("roof")).toBe("roof");
    expect(cueKind("canopy")).toBe("roof");
    expect(cueKind("exterior_wall")).toBe("tap");
  });
});

describe("BuildSoundPlayer", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("is silent and safe where Web Audio is unavailable", () => {
    vi.stubGlobal("AudioContext", undefined);
    const player = new BuildSoundPlayer(REVEAL.sound);
    expect(() => {
      player.tap({ kind: "tap", height: 0.5 });
      player.tap({ kind: "glass", height: 0.9 });
      player.dispose();
    }).not.toThrow();
  });
});

describe("sound preference", () => {
  it("is on by default and remembered when switched", () => {
    expect(useRevealStore.getState().soundOn).toBe(true);
    useRevealStore.getState().setSound(false);
    expect(useRevealStore.getState().soundOn).toBe(false);
    expect(localStorage.getItem("buildai.reveal.sound")).toBe("off");
    useRevealStore.getState().setSound(true);
    expect(localStorage.getItem("buildai.reveal.sound")).toBe("on");
  });
});
