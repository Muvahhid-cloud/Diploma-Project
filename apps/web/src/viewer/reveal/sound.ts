// Construction sound (docs/3d-engine.md §25.9): synthesized with the Web Audio API — no sound
// files, nothing loaded. `BuildSoundDriver` is pure: it turns the construction schedule into tap
// cues for each frame interval (more growing elements → denser taps; pitch follows the height of
// the growing front). `BuildSoundPlayer` plays each cue as a short, bright plastic snap — now and
// then a double "click-clack", like a piece pressed into place — and nothing else (no music, no
// pad, no chime). Sound never affects the model or the animation; it is display only.

import type { REVEAL } from "../render-settings";
import { type ConstructionStage, type ConstructionStep, frontEase, type StepTiming } from "./order";

type SoundSettings = (typeof REVEAL)["sound"];

export type CueKind = "tap" | "glass" | "roof";

export interface SoundCue {
  kind: CueKind;
  /** Height of the growing front in the whole building, 0 (lowest base) … 1 (highest top). */
  height: number;
}

export function cueKind(stage: ConstructionStage): CueKind {
  if (stage === "opening") return "glass";
  if (stage === "roof" || stage === "canopy") return "roof";
  return "tap";
}

/** Turns the schedule into tap cues per frame interval. Deterministic for the same intervals. */
export class BuildSoundDriver {
  private carry = 0;
  private turn = 0;
  private readonly low: number;
  private readonly span: number;

  constructor(
    private readonly steps: readonly ConstructionStep[],
    private readonly timings: ReadonlyMap<string, StepTiming>,
    private readonly settings: { tapsPerElement: number; maxTapsPerSecond: number },
  ) {
    let low = Infinity;
    let high = -Infinity;
    for (const t of timings.values()) {
      low = Math.min(low, t.baseZ);
      high = Math.max(high, t.topZ);
    }
    this.low = Number.isFinite(low) ? low : 0;
    this.span = Number.isFinite(high) && high > low ? high - low : 1;
  }

  /** Cues for the interval (prev, now]; nothing when time does not move forward. */
  advance(prev: number, now: number): SoundCue[] {
    if (!(now > prev)) return [];
    const growing: { step: ConstructionStep; timing: StepTiming }[] = [];
    for (const step of this.steps) {
      // Only the house makes sound; the site (trees, bushes, fence, paths) grows silently.
      if (step.stage === "site") continue;
      const timing = this.timings.get(step.id);
      if (timing && timing.from < now && timing.end > prev) growing.push({ step, timing });
    }
    if (growing.length === 0) {
      this.carry = 0;
      return [];
    }
    const rate = Math.min(
      this.settings.maxTapsPerSecond,
      growing.length * this.settings.tapsPerElement,
    );
    this.carry += rate * (now - prev);
    const count = Math.floor(this.carry);
    this.carry -= count;
    const cues: SoundCue[] = [];
    for (let i = 0; i < count; i++) {
      const { step, timing } = growing[this.turn++ % growing.length]!;
      const k = (now - timing.from) / Math.max(1e-6, timing.end - timing.from);
      const front = timing.baseZ + frontEase(k) * (timing.topZ - timing.baseZ);
      const height = Math.min(1, Math.max(0, (front - this.low) / this.span));
      cues.push({ kind: cueKind(step.stage), height });
    }
    return cues;
  }
}

type AudioContextClass = typeof AudioContext;

function audioContextClass(): AudioContextClass | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as {
    AudioContext?: AudioContextClass;
    webkitAudioContext?: AudioContextClass;
  };
  return w.AudioContext ?? w.webkitAudioContext ?? null;
}

/** Plays the construction snaps. Every method is a no-op where Web Audio is unavailable. */
export class BuildSoundPlayer {
  private ctx: AudioContext | null = null;
  private master: GainNode | null = null;
  private noise: AudioBuffer | null = null;
  /** Creating the context failed once (no audio device, blocked): never retry per snap. */
  private failed = false;

  constructor(private readonly settings: SoundSettings) {}

  private context(): AudioContext | null {
    if (this.ctx) return this.ctx;
    if (this.failed) return null;
    const Ctx = audioContextClass();
    if (!Ctx) {
      this.failed = true;
      return null;
    }
    try {
      const ctx = new Ctx();
      const compressor = ctx.createDynamicsCompressor();
      const master = ctx.createGain();
      master.gain.value = this.settings.volume;
      master.connect(compressor);
      compressor.connect(ctx.destination);
      const length = Math.floor(ctx.sampleRate * 0.04);
      const noise = ctx.createBuffer(1, length, ctx.sampleRate);
      const data = noise.getChannelData(0);
      for (let i = 0; i < length; i++) data[i] = Math.random() * 2 - 1;
      this.ctx = ctx;
      this.master = master;
      this.noise = noise;
      // Browsers start a context suspended until the page had a user gesture.
      if (ctx.state === "suspended") void ctx.resume().catch(() => undefined);
      return ctx;
    } catch {
      this.failed = true;
      return null;
    }
  }

  /**
   * Open the audio device ahead of time: creating the context costs a few hundred ms (measured
   * 290 ms), which must not land on a frame of the construction.
   */
  prepare(): void {
    this.context();
  }

  /** One click: band-passed noise with a tiny ring at the same pitch, a few ms long. */
  private click(ctx: AudioContext, freq: number, decay: number, gain: number, at: number): void {
    if (!this.master || !this.noise) return;
    const src = ctx.createBufferSource();
    src.buffer = this.noise;
    const band = ctx.createBiquadFilter();
    band.type = "bandpass";
    band.frequency.value = freq;
    band.Q.value = this.settings.q;
    const env = ctx.createGain();
    env.gain.setValueAtTime(0.0001, at);
    env.gain.exponentialRampToValueAtTime(
      gain * this.settings.noiseLevel,
      at + this.settings.attack,
    );
    env.gain.exponentialRampToValueAtTime(0.0001, at + decay);
    src.connect(band);
    band.connect(env);
    env.connect(this.master);
    src.start(at);
    src.stop(at + decay + 0.01);

    const osc = ctx.createOscillator();
    osc.type = "sine";
    osc.frequency.value = freq * 1.02;
    const ring = ctx.createGain();
    ring.gain.setValueAtTime(0.0001, at);
    ring.gain.exponentialRampToValueAtTime(
      gain * this.settings.ringLevel,
      at + this.settings.attack,
    );
    ring.gain.exponentialRampToValueAtTime(0.0001, at + decay * 0.8);
    osc.connect(ring);
    ring.connect(this.master);
    osc.start(at);
    osc.stop(at + decay + 0.01);
  }

  /** One piece laid: a plastic snap, sometimes a double click-clack. */
  tap(cue: SoundCue): void {
    const ctx = this.context();
    // Still suspended (no user gesture yet): skip, rather than queue snaps that would all play
    // at once when audio starts.
    if (!ctx || ctx.state !== "running") return;
    const s = this.settings;
    const jitter = 1 + (Math.random() - 0.5) * 0.12;
    const base =
      cue.kind === "glass"
        ? s.glassPitch
        : cue.kind === "roof"
          ? s.roofPitch
          : s.snapPitch.low + cue.height * (s.snapPitch.high - s.snapPitch.low);
    const freq = base * jitter;
    const decay = cue.kind === "glass" ? s.glassDecay : s.decay;
    const gain = 0.6 + Math.random() * 0.4;
    const now = ctx.currentTime;
    this.click(ctx, freq, decay, gain, now);
    if (Math.random() < s.doubleChance) {
      const [a, b] = s.doubleGap;
      this.click(ctx, freq * 0.92, decay, gain * 0.7, now + a + Math.random() * (b - a));
    }
  }

  dispose(): void {
    const ctx = this.ctx;
    this.ctx = null;
    this.master = null;
    this.noise = null;
    if (ctx) void ctx.close().catch(() => undefined);
  }
}

let shared: BuildSoundPlayer | null = null;

/** The page's construction sound player; its audio context is created on first use. */
export function buildSound(settings: SoundSettings): BuildSoundPlayer {
  shared ??= new BuildSoundPlayer(settings);
  return shared;
}
