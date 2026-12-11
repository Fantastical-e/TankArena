/* Adaptive low-fatigue tactical music & subtle Foley SFX engine (Web Audio API).
 * Inspired by Wii Play: Tanks! (woody marimba & plucked bass) and Into the Breach
 * (warm low-pass harmony & smooth vertical stem layering). Zero external files.
 */

const STORAGE_KEY = "tankarena_audio_v1";

const DEFAULT_PREFS = {
  muted: false,
  bgmVol: 0.34,
  sfxVol: 0.38,
  style: "tactical", // "tactical" | "ambient"
};

function loadPrefs() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return {...DEFAULT_PREFS};
    const parsed = JSON.parse(raw);
    return {
      muted: Boolean(parsed.muted),
      bgmVol: Math.max(0, Math.min(1, Number(parsed.bgmVol ?? DEFAULT_PREFS.bgmVol))),
      sfxVol: Math.max(0, Math.min(1, Number(parsed.sfxVol ?? DEFAULT_PREFS.sfxVol))),
      style: parsed.style === "ambient" ? "ambient" : "tactical",
    };
  } catch {
    return {...DEFAULT_PREFS};
  }
}

function savePrefs(prefs) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
  } catch {
    // Ignore storage quota / private mode errors.
  }
}

function midiToHz(midi) {
  return 440 * Math.pow(2, (midi - 69) / 12);
}

// 8-bar D Dorian tactical progression (warm, focused, never gloomy or shrill)
const CHORDS = [
  [50, 57, 60, 64, 65], // Bar 0: Dm9
  [50, 57, 60, 64, 65], // Bar 1: Dm9
  [43, 53, 57, 59, 64], // Bar 2: G13
  [43, 53, 57, 59, 62], // Bar 3: G9
  [45, 52, 55, 60, 64], // Bar 4: Am7
  [45, 52, 55, 60, 62], // Bar 5: Am11
  [46, 53, 57, 62, 64], // Bar 6: BbMaj7(#11) warm lift
  [45, 52, 55, 62, 64], // Bar 7: A7sus4 turnaround
];

// Playful Wii-Tanks-inspired syncopated bass pattern per bar (MIDI notes, null = rest)
const BASS_PATTERNS = [
  [38, null, null, 45, null, null, 41, null, 38, null, 43, null, 45, null, null, null],
  [38, null, null, 45, null, null, 43, null, 41, null, null, 43, 45, null, 41, null],
  [43, null, null, 50, null, null, 47, null, 43, null, 45, null, 47, null, null, null],
  [43, null, null, 50, null, null, 45, null, 43, null, null, 47, 45, null, 43, null],
  [45, null, null, 52, null, null, 48, null, 45, null, 43, null, 48, null, null, null],
  [45, null, null, 52, null, null, 50, null, 48, null, null, 45, 43, null, 45, null],
  [46, null, null, 53, null, null, 50, null, 46, null, 48, null, 50, null, null, null],
  [45, null, null, 52, null, null, 48, null, 45, null, null, 43, 41, null, 40, null],
];

// Sparse marimba counter-melody variations (only audible during duel/tension layer)
const MELODY_PHRASES = [
  [
    [null, null, 74, null, null, 72, null, null, 69, null, null, 72, null, null, null, null],
    [null, null, null, 74, null, null, 76, null, null, null, 72, null, 69, null, null, null],
    [null, null, 71, null, null, 74, null, null, 76, null, null, 74, null, null, null, null],
    [null, null, null, 72, null, null, 71, null, null, null, 69, null, null, null, null, null],
    [null, null, 72, null, null, 76, null, null, 79, null, null, 76, null, null, null, null],
    [null, null, null, 74, null, null, 72, null, null, null, 69, null, null, null, null, null],
    [null, null, 74, null, null, 77, null, null, 76, null, null, 74, null, null, null, null],
    [null, null, null, 76, null, null, 74, null, 72, null, null, 69, null, null, null, null],
  ],
  [
    [null, null, 69, null, null, 74, null, null, 72, null, null, null, 69, null, null, null],
    [null, null, null, 72, null, null, 74, null, null, 76, null, null, 74, null, null, null],
    [null, null, 74, null, null, 71, null, null, 69, null, null, 71, null, null, null, null],
    [null, null, null, 74, null, null, 76, null, null, null, 74, null, null, null, null, null],
    [null, null, 76, null, null, 72, null, null, 69, null, null, 72, null, null, null, null],
    [null, null, null, 76, null, null, 74, null, null, 72, null, null, 69, null, null, null],
    [null, null, 77, null, null, 74, null, null, 72, null, null, 74, null, null, null, null],
    [null, null, null, 72, null, null, 74, null, null, 76, null, null, null, null, null, null],
  ],
];

// Scene -> target stem gains [pad, bass, perc, melody]
const SCENE_LAYERS = {
  idle:   [0.0,  0.0,  0.0,  0.0],
  menu:   [0.72, 0.22, 0.0,  0.0],
  battle: [0.68, 0.78, 0.65, 0.14],
  duel:   [0.64, 0.85, 0.82, 0.78],
  buffer: [0.58, 0.35, 0.20, 0.35],
};

class TankAudioEngine {
  constructor() {
    this.prefs = loadPrefs();
    this.ctx = null;
    this.masterGain = null;
    this.bgmGain = null;
    this.sfxGain = null;
    this.stems = {};
    this.noiseBuffer = null;

    this.scene = "idle";
    this.running = false;
    this.timer = null;
    this.nextStepTime = 0;
    this.stepIndex = 0;
    this.phraseCount = 0;
    this.lastSfxAt = Object.create(null);
    this.listeners = new Set();
    this.gestureBound = false;

    this._bindLifecycle();
  }

  _bindLifecycle() {
    if (typeof document === "undefined") return;
    document.addEventListener("visibilitychange", () => {
      if (!this.ctx || !this.masterGain) return;
      const now = this.ctx.currentTime;
      if (document.hidden) {
        this.masterGain.gain.cancelScheduledValues(now);
        this.masterGain.gain.setTargetAtTime(0.0001, now, 0.12);
      } else {
        this._applyMasterGain();
        if (this.ctx.state === "suspended" && !this.prefs.muted) {
          this.ctx.resume().catch(() => {});
        }
      }
    });

    const unlock = () => {
      this._ensureContext();
      if (this.ctx && this.ctx.state === "suspended" && !this.prefs.muted) {
        this.ctx.resume().then(() => {
          if (this.scene !== "idle") this._startSequencer();
          this._notify();
        }).catch(() => {});
      }
    };
    if (!this.gestureBound) {
      this.gestureBound = true;
      for (const evt of ["pointerdown", "keydown"]) {
        window.addEventListener(evt, unlock, {passive: true});
      }
    }
  }

  _ensureContext() {
    if (this.ctx) return this.ctx;
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return null;
    const ctx = new AudioCtx();
    this.ctx = ctx;

    // Gentle master dynamics compressor to keep everything velvety and non-fatiguing
    const comp = ctx.createDynamicsCompressor();
    comp.threshold.value = -16;
    comp.knee.value = 18;
    comp.ratio.value = 3.5;
    comp.attack.value = 0.008;
    comp.release.value = 0.18;

    this.masterGain = ctx.createGain();
    this.masterGain.gain.value = this.prefs.muted ? 0.0001 : 0.92;
    this.masterGain.connect(comp);
    comp.connect(ctx.destination);

    // BGM bus: warm low-pass filter (1350 Hz) + short studio room reverb send
    this.bgmGain = ctx.createGain();
    this.bgmGain.gain.value = this.prefs.bgmVol * 0.55;

    const bgmFilter = ctx.createBiquadFilter();
    bgmFilter.type = "lowpass";
    bgmFilter.frequency.value = 1350;
    bgmFilter.Q.value = 0.65;

    const dryGain = ctx.createGain();
    dryGain.gain.value = 0.76;
    const wetGain = ctx.createGain();
    wetGain.gain.value = 0.24;

    const convolver = ctx.createConvolver();
    convolver.buffer = this._makeImpulse(ctx, 0.58, 2.8);

    this.bgmGain.connect(bgmFilter);
    bgmFilter.connect(dryGain);
    bgmFilter.connect(convolver);
    convolver.connect(wetGain);
    dryGain.connect(this.masterGain);
    wetGain.connect(this.masterGain);

    // 4 vertical stem gain nodes
    for (const key of ["pad", "bass", "perc", "melody"]) {
      const g = ctx.createGain();
      g.gain.value = 0.0001;
      g.connect(this.bgmGain);
      this.stems[key] = g;
    }

    // SFX bus (separate warm high-cut at 4200Hz so SFX stay crisp yet never shrill)
    this.sfxGain = ctx.createGain();
    this.sfxGain.gain.value = this.prefs.sfxVol * 0.52;
    const sfxFilter = ctx.createBiquadFilter();
    sfxFilter.type = "lowpass";
    sfxFilter.frequency.value = 4200;
    this.sfxGain.connect(sfxFilter);
    sfxFilter.connect(this.masterGain);

    // Reusable short noise buffer for soft brushed percussion & burst thump
    const len = Math.floor(ctx.sampleRate * 0.5);
    const nBuf = ctx.createBuffer(1, len, ctx.sampleRate);
    const ch = nBuf.getChannelData(0);
    let last = 0;
    for (let i = 0; i < len; i++) {
      const white = Math.random() * 2 - 1;
      // Slight pinking filter for warmer, less hissy texture
      last = (last + 0.08 * white) / 1.08;
      ch[i] = last * 2.4;
    }
    this.noiseBuffer = nBuf;

    this._applySceneGains(0.6);
    return ctx;
  }

  _makeImpulse(ctx, duration, decay) {
    const rate = ctx.sampleRate;
    const length = Math.floor(rate * duration);
    const impulse = ctx.createBuffer(2, length, rate);
    for (let c = 0; c < 2; c++) {
      const data = impulse.getChannelData(c);
      let lp = 0;
      for (let i = 0; i < length; i++) {
        const env = Math.pow(1 - i / length, decay);
        const w = Math.random() * 2 - 1;
        lp = lp * 0.65 + w * 0.35;
        data[i] = lp * env;
      }
    }
    return impulse;
  }

  _applyMasterGain() {
    if (!this.ctx || !this.masterGain) return;
    const now = this.ctx.currentTime;
    const target = (this.prefs.muted || document.hidden) ? 0.0001 : 0.92;
    this.masterGain.gain.cancelScheduledValues(now);
    this.masterGain.gain.setTargetAtTime(target, now, 0.08);
  }

  _applySceneGains(rampSec = 1.6) {
    if (!this.ctx || !this.stems.pad) return;
    const base = SCENE_LAYERS[this.scene] || SCENE_LAYERS.idle;
    const isAmbient = this.prefs.style === "ambient";
    const targets = {
      pad: base[0],
      bass: isAmbient ? base[1] * 0.45 : base[1],
      perc: isAmbient ? 0.0 : base[2],
      melody: isAmbient ? 0.0 : base[3],
    };
    const now = this.ctx.currentTime;
    const tc = Math.max(0.15, rampSec * 0.35);
    for (const [k, val] of Object.entries(targets)) {
      const g = this.stems[k].gain;
      g.cancelScheduledValues(now);
      g.setTargetAtTime(Math.max(0.0001, val), now, tc);
    }
  }

  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  _notify() {
    for (const fn of this.listeners) fn(this.getState());
  }

  getState() {
    return {
      ...this.prefs,
      scene: this.scene,
      unlocked: Boolean(this.ctx && this.ctx.state === "running"),
    };
  }

  setMuted(muted) {
    this.prefs.muted = Boolean(muted);
    savePrefs(this.prefs);
    this._ensureContext();
    if (!this.prefs.muted && this.ctx && this.ctx.state === "suspended") {
      this.ctx.resume().catch(() => {});
    }
    this._applyMasterGain();
    if (!this.prefs.muted && this.scene !== "idle") this._startSequencer();
    this._notify();
  }

  toggleMute() {
    this.setMuted(!this.prefs.muted);
  }

  setBgmVol(vol) {
    this.prefs.bgmVol = Math.max(0, Math.min(1, Number(vol)));
    savePrefs(this.prefs);
    if (this.ctx && this.bgmGain) {
      this.bgmGain.gain.setTargetAtTime(this.prefs.bgmVol * 0.55, this.ctx.currentTime, 0.06);
    }
    this._notify();
  }

  setSfxVol(vol) {
    this.prefs.sfxVol = Math.max(0, Math.min(1, Number(vol)));
    savePrefs(this.prefs);
    if (this.ctx && this.sfxGain) {
      this.sfxGain.gain.setTargetAtTime(this.prefs.sfxVol * 0.52, this.ctx.currentTime, 0.06);
    }
    this._notify();
  }

  setStyle(style) {
    this.prefs.style = style === "ambient" ? "ambient" : "tactical";
    savePrefs(this.prefs);
    this._applySceneGains(1.2);
    this._notify();
  }

  setScene(nextScene, rampSec = 1.6) {
    const valid = SCENE_LAYERS[nextScene] ? nextScene : "idle";
    if (valid === this.scene) return;
    this.scene = valid;
    if (valid === "idle") {
      this._applySceneGains(0.6);
      return;
    }
    if (this.ctx && this.ctx.state === "running") {
      this._startSequencer();
    }
    this._applySceneGains(rampSec);
    this._notify();
  }

  _startSequencer() {
    if (this.running || !this.ctx) return;
    this.running = true;
    this.nextStepTime = this.ctx.currentTime + 0.08;
    this.timer = setInterval(() => this._scheduler(), 35);
  }

  _scheduler() {
    if (!this.ctx || this.ctx.state !== "running") return;
    if (this.prefs.muted || document.hidden || this.scene === "idle") {
      this.nextStepTime = this.ctx.currentTime + 0.08;
      return;
    }
    const stepDur = 60 / 106 / 4; // 106 BPM 16th note (~0.1415s)
    const lookahead = 0.14;
    while (this.nextStepTime < this.ctx.currentTime + lookahead) {
      const swing = (this.stepIndex % 2 === 1) ? 0.013 : 0.0;
      this._scheduleStep(this.stepIndex, this.nextStepTime + swing, stepDur);
      this.nextStepTime += stepDur;
      this.stepIndex = (this.stepIndex + 1) % 128;
      if (this.stepIndex === 0) this.phraseCount += 1;
    }
  }

  _scheduleStep(step, t, stepDur) {
    const bar = Math.floor(step / 16);
    const beat16 = step % 16;

    // Layer 0: Warm Felt Rhodes Chords (strummed gently on bar downbeat + subtle mid-bar breath)
    if (beat16 === 0) {
      const chord = CHORDS[bar];
      chord.forEach((midi, idx) => {
        this._playRhodes(midi, t + idx * 0.014, stepDur * 15.2, 0.085 - idx * 0.006);
      });
    } else if (beat16 === 10 && bar % 2 === 1) {
      // Soft anticipatory chord ghost on beat 3.5 of odd bars
      const chord = CHORDS[bar];
      this._playRhodes(chord[2], t, stepDur * 5.2, 0.042);
      this._playRhodes(chord[3], t + 0.012, stepDur * 5.2, 0.038);
    }

    // Layer 1: Muted Plucked Upright/Synth Bass (Wii Tanks groove)
    const bassNote = BASS_PATTERNS[bar][beat16];
    if (bassNote !== null) {
      this._playBass(bassNote, t, stepDur * 2.4, beat16 === 0 ? 0.24 : 0.18);
    }

    // Layer 2: Soft Brushed Rimshot & Shaker Pulse
    if (beat16 === 0 || beat16 === 10) {
      this._playSoftKick(t, beat16 === 0 ? 0.18 : 0.10);
    }
    if (beat16 === 4 || beat16 === 12) {
      this._playRimTick(t, 0.09);
    }
    if (beat16 % 2 === 0) {
      const accent = (beat16 === 2 || beat16 === 6 || beat16 === 14) ? 0.045 : 0.025;
      this._playShaker(t, accent);
    }

    // Layer 3: Woody Marimba Counter-Melody (alternates phrases so loops feel organic)
    const phrase = MELODY_PHRASES[this.phraseCount % MELODY_PHRASES.length];
    const melNote = phrase[bar][beat16];
    if (melNote !== null) {
      this._playMarimba(melNote, t, stepDur * 2.6, 0.12);
    }
  }

  _playRhodes(midi, t, dur, peak) {
    const ctx = this.ctx;
    const osc1 = ctx.createOscillator();
    const osc2 = ctx.createOscillator();
    const g = ctx.createGain();
    const f = midiToHz(midi);
    osc1.type = "sine";
    osc1.frequency.setValueAtTime(f, t);
    osc2.type = "triangle";
    osc2.frequency.setValueAtTime(f * 2, t);
    const g2 = ctx.createGain();
    g2.gain.setValueAtTime(0.14, t);
    g2.gain.exponentialRampToValueAtTime(0.001, t + Math.min(0.45, dur * 0.4));

    g.gain.setValueAtTime(0.0001, t);
    g.gain.linearRampToValueAtTime(peak, t + 0.028);
    g.gain.exponentialRampToValueAtTime(peak * 0.42, t + dur * 0.55);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);

    osc1.connect(g);
    osc2.connect(g2);
    g2.connect(g);
    g.connect(this.stems.pad);
    osc1.start(t);
    osc2.start(t);
    osc1.stop(t + dur + 0.04);
    osc2.stop(t + dur + 0.04);
  }

  _playBass(midi, t, dur, peak) {
    const ctx = this.ctx;
    const osc = ctx.createOscillator();
    const filt = ctx.createBiquadFilter();
    const g = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(midiToHz(midi), t);

    filt.type = "lowpass";
    filt.frequency.setValueAtTime(520, t);
    filt.frequency.exponentialRampToValueAtTime(190, t + dur * 0.7);

    g.gain.setValueAtTime(0.0001, t);
    g.gain.linearRampToValueAtTime(peak, t + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, t + dur);

    osc.connect(filt);
    filt.connect(g);
    g.connect(this.stems.bass);
    osc.start(t);
    osc.stop(t + dur + 0.03);
  }

  _playMarimba(midi, t, dur, peak) {
    const ctx = this.ctx;
    const f = midiToHz(midi);
    const osc = ctx.createOscillator();
    const knock = ctx.createOscillator();
    const g = ctx.createGain();
    const kg = ctx.createGain();

    osc.type = "sine";
    osc.frequency.setValueAtTime(f, t);
    knock.type = "sine";
    knock.frequency.setValueAtTime(f * 3.98, t); // woody marimba 4th harmonic bar overtone

    g.gain.setValueAtTime(0.0001, t);
    g.gain.linearRampToValueAtTime(peak, t + 0.006);
    g.gain.exponentialRampToValueAtTime(0.0001, t + Math.min(0.42, dur));

    kg.gain.setValueAtTime(peak * 0.28, t);
    kg.gain.exponentialRampToValueAtTime(0.0001, t + 0.028);

    osc.connect(g);
    knock.connect(kg);
    kg.connect(g);
    g.connect(this.stems.melody);
    osc.start(t);
    knock.start(t);
    osc.stop(t + 0.45);
    knock.stop(t + 0.04);
  }

  _playSoftKick(t, peak) {
    const ctx = this.ctx;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(105, t);
    osc.frequency.exponentialRampToValueAtTime(48, t + 0.085);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.linearRampToValueAtTime(peak, t + 0.005);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.11);
    osc.connect(g);
    g.connect(this.stems.perc);
    osc.start(t);
    osc.stop(t + 0.13);
  }

  _playRimTick(t, peak) {
    if (!this.noiseBuffer) return;
    const ctx = this.ctx;
    const src = ctx.createBufferSource();
    src.buffer = this.noiseBuffer;
    const bp = ctx.createBiquadFilter();
    bp.type = "bandpass";
    bp.frequency.value = 1450;
    bp.Q.value = 3.2;
    const g = ctx.createGain();
    g.gain.setValueAtTime(peak, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.032);
    src.connect(bp);
    bp.connect(g);
    g.connect(this.stems.perc);
    src.start(t);
    src.stop(t + 0.04);
  }

  _playShaker(t, peak) {
    if (!this.noiseBuffer) return;
    const ctx = this.ctx;
    const src = ctx.createBufferSource();
    src.buffer = this.noiseBuffer;
    const bp = ctx.createBiquadFilter();
    bp.type = "bandpass";
    bp.frequency.value = 2800;
    bp.Q.value = 1.6;
    const g = ctx.createGain();
    g.gain.setValueAtTime(peak, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.025);
    src.connect(bp);
    bp.connect(g);
    g.connect(this.stems.perc);
    src.start(t, Math.random() * 0.25);
    src.stop(t + 0.032);
  }

  // ---- Subtle, rate-limited Tactical SFX ----

  _allowSfx(key, cooldownMs) {
    if (this.prefs.muted || this.prefs.sfxVol <= 0.001 || document.hidden) return false;
    if (!this.ctx || this.ctx.state !== "running") return false;
    const nowMs = performance.now();
    if (nowMs - (this.lastSfxAt[key] || 0) < cooldownMs) return false;
    this.lastSfxAt[key] = nowMs;
    return true;
  }

  playEvents(events) {
    if (!events || !events.length) return;
    for (const ev of events) {
      const kind = ev.kind;
      if (kind === "shot") {
        const proj = ev.projectile || "bullet";
        if (proj === "bullet") this._sfxShot();
        else if (proj === "guided") this._sfxGuidedLaunch();
        else if (proj === "burst") this._sfxBurstLaunch();
      } else if (kind === "bounce") {
        this._sfxBounce();
      } else if (kind === "box_spawned") {
        this._sfxBoxSpawn();
      } else if (kind === "pickup") {
        this._sfxPickup();
      } else if (kind === "used") {
        if (ev.item === "shield") this._sfxShieldOn();
      } else if (kind === "laser") {
        this._sfxLaser();
      } else if (kind === "burst_exploded") {
        this._sfxBurstExplode();
      } else if (kind === "shield_blocked") {
        this._sfxShieldBlock();
      } else if (kind === "eliminated") {
        this._sfxEliminated();
      }
    }
  }

  playRoundEnd(hasWinner) {
    if (!this._allowSfx("round_end", 400)) return;
    const ctx = this.ctx;
    const now = ctx.currentTime + 0.02;
    const notes = hasWinner ? [62, 66, 69, 76] : [62, 65, 69]; // Dmaj9 win vs soft Dm draw
    notes.forEach((m, i) => {
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(midiToHz(m), now + i * 0.065);
      g.gain.setValueAtTime(0.0001, now + i * 0.065);
      g.gain.linearRampToValueAtTime(0.11, now + i * 0.065 + 0.015);
      g.gain.exponentialRampToValueAtTime(0.0001, now + i * 0.065 + 0.55);
      osc.connect(g);
      g.connect(this.sfxGain);
      osc.start(now + i * 0.065);
      osc.stop(now + i * 0.065 + 0.6);
    });
  }

  _sfxShot() {
    if (!this._allowSfx("shot", 95)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(215 + (Math.random() - 0.5) * 18, t);
    osc.frequency.exponentialRampToValueAtTime(88, t + 0.055);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.linearRampToValueAtTime(0.14, t + 0.005);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.065);
    osc.connect(g);
    g.connect(this.sfxGain);
    osc.start(t);
    osc.stop(t + 0.075);
  }

  _sfxBounce() {
    if (!this._allowSfx("bounce", 130)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(760 + (Math.random() - 0.5) * 90, t);
    g.gain.setValueAtTime(0.048, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.026);
    osc.connect(g);
    g.connect(this.sfxGain);
    osc.start(t);
    osc.stop(t + 0.032);
  }

  _sfxBoxSpawn() {
    if (!this._allowSfx("box", 250)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    [74, 81].forEach((m, i) => {
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(midiToHz(m), t + i * 0.07);
      g.gain.setValueAtTime(0.075, t + i * 0.07);
      g.gain.exponentialRampToValueAtTime(0.0001, t + i * 0.07 + 0.24);
      osc.connect(g);
      g.connect(this.sfxGain);
      osc.start(t + i * 0.07);
      osc.stop(t + i * 0.07 + 0.26);
    });
  }

  _sfxPickup() {
    if (!this._allowSfx("pickup", 140)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    [74, 77, 81].forEach((m, i) => {
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(midiToHz(m), t + i * 0.048);
      g.gain.setValueAtTime(0.11, t + i * 0.048);
      g.gain.exponentialRampToValueAtTime(0.0001, t + i * 0.048 + 0.22);
      osc.connect(g);
      g.connect(this.sfxGain);
      osc.start(t + i * 0.048);
      osc.stop(t + i * 0.048 + 0.25);
    });
  }

  _sfxShieldOn() {
    if (!this._allowSfx("shield_on", 180)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    [69, 76, 83].forEach((m) => {
      const osc = ctx.createOscillator();
      const g = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(midiToHz(m), t);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.linearRampToValueAtTime(0.075, t + 0.06);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.42);
      osc.connect(g);
      g.connect(this.sfxGain);
      osc.start(t);
      osc.stop(t + 0.45);
    });
  }

  _sfxShieldBlock() {
    if (!this._allowSfx("shield_block", 120)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(1046, t);
    osc.frequency.exponentialRampToValueAtTime(1318, t + 0.08);
    g.gain.setValueAtTime(0.14, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.25);
    osc.connect(g);
    g.connect(this.sfxGain);
    osc.start(t);
    osc.stop(t + 0.28);
  }

  _sfxLaser() {
    if (!this._allowSfx("laser", 140)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "sawtooth";
    osc.frequency.setValueAtTime(980, t);
    osc.frequency.exponentialRampToValueAtTime(310, t + 0.18);
    const bp = ctx.createBiquadFilter();
    bp.type = "lowpass";
    bp.frequency.setValueAtTime(1600, t);
    bp.frequency.exponentialRampToValueAtTime(520, t + 0.18);
    g.gain.setValueAtTime(0.0001, t);
    g.gain.linearRampToValueAtTime(0.16, t + 0.008);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.21);
    osc.connect(bp);
    bp.connect(g);
    g.connect(this.sfxGain);
    osc.start(t);
    osc.stop(t + 0.23);
  }

  _sfxBurstLaunch() {
    if (!this._allowSfx("burst_launch", 140)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(170, t);
    osc.frequency.exponentialRampToValueAtTime(280, t + 0.09);
    g.gain.setValueAtTime(0.14, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.11);
    osc.connect(g);
    g.connect(this.sfxGain);
    osc.start(t);
    osc.stop(t + 0.13);
  }

  _sfxBurstExplode() {
    if (!this._allowSfx("burst_exp", 160)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    // Warm low thump
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(135, t);
    osc.frequency.exponentialRampToValueAtTime(42, t + 0.22);
    g.gain.setValueAtTime(0.24, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.26);
    osc.connect(g);
    g.connect(this.sfxGain);
    osc.start(t);
    osc.stop(t + 0.28);
    // Soft filtered scatter tail
    if (this.noiseBuffer) {
      const src = ctx.createBufferSource();
      src.buffer = this.noiseBuffer;
      const bp = ctx.createBiquadFilter();
      bp.type = "bandpass";
      bp.frequency.value = 950;
      bp.Q.value = 0.9;
      const ng = ctx.createGain();
      ng.gain.setValueAtTime(0.12, t);
      ng.gain.exponentialRampToValueAtTime(0.0001, t + 0.22);
      src.connect(bp);
      bp.connect(ng);
      ng.connect(this.sfxGain);
      src.start(t);
      src.stop(t + 0.24);
    }
  }

  _sfxGuidedLaunch() {
    if (!this._allowSfx("guided", 180)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(320, t);
    osc.frequency.exponentialRampToValueAtTime(540, t + 0.14);
    g.gain.setValueAtTime(0.11, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.18);
    osc.connect(g);
    g.connect(this.sfxGain);
    osc.start(t);
    osc.stop(t + 0.20);
  }

  _sfxEliminated() {
    if (!this._allowSfx("elim", 140)) return;
    const ctx = this.ctx;
    const t = ctx.currentTime;
    const osc = ctx.createOscillator();
    const g = ctx.createGain();
    osc.type = "triangle";
    osc.frequency.setValueAtTime(195, t);
    osc.frequency.exponentialRampToValueAtTime(64, t + 0.24);
    g.gain.setValueAtTime(0.22, t);
    g.gain.exponentialRampToValueAtTime(0.0001, t + 0.28);
    osc.connect(g);
    g.connect(this.sfxGain);
    osc.start(t);
    osc.stop(t + 0.30);
  }
}

export const audio = new TankAudioEngine();

/**
 * Mount a compact, unobtrusive audio control pill + settings popover.
 * @param {HTMLElement} container
 * @param {{dark?: boolean, compact?: boolean}} opts
 */
export function mountAudioControl(container, opts = {}) {
  if (!container) return;
  const wrap = document.createElement("div");
  wrap.className = "audio-ctrl" + (opts.dark ? " audio-dark" : "");

  const toggleBtn = document.createElement("button");
  toggleBtn.type = "button";
  toggleBtn.className = opts.compact ? "quiet-button audio-btn" : "button small audio-btn";
  toggleBtn.title = "点击打开音效与背景音乐设置";

  const pop = document.createElement("div");
  pop.className = "audio-popover";
  pop.hidden = true;

  const muteRow = document.createElement("div");
  muteRow.className = "audio-row";
  const muteLabel = document.createElement("span");
  muteLabel.textContent = "音频总开关";
  const muteBtn = document.createElement("button");
  muteBtn.type = "button";
  muteBtn.className = "quiet-button";
  muteRow.append(muteLabel, muteBtn);

  const makeSlider = (labelText, initVal, onInput) => {
    const row = document.createElement("label");
    row.className = "audio-slider-row";
    const head = document.createElement("span");
    head.className = "audio-slider-head";
    const title = document.createElement("span");
    title.textContent = labelText;
    const valEl = document.createElement("span");
    valEl.className = "muted";
    valEl.textContent = `${Math.round(initVal * 100)}%`;
    head.append(title, valEl);
    const input = document.createElement("input");
    input.type = "range";
    input.min = "0";
    input.max = "100";
    input.value = String(Math.round(initVal * 100));
    input.oninput = () => {
      valEl.textContent = `${input.value}%`;
      onInput(Number(input.value) / 100);
    };
    row.append(head, input);
    return {row, input, valEl};
  };

  const st0 = audio.getState();
  const bgmCtrl = makeSlider("背景音乐", st0.bgmVol, v => audio.setBgmVol(v));
  const sfxCtrl = makeSlider("战场音效", st0.sfxVol, v => audio.setSfxVol(v));

  const styleRow = document.createElement("div");
  styleRow.className = "audio-row";
  const styleLabel = document.createElement("span");
  styleLabel.textContent = "配乐风格";
  const styleSelect = document.createElement("select");
  styleSelect.className = "audio-select";
  for (const [val, txt] of [["tactical", "战术木琴"], ["ambient", "极简氛围"]]) {
    const opt = document.createElement("option");
    opt.value = val;
    opt.textContent = txt;
    styleSelect.append(opt);
  }
  styleSelect.value = st0.style;
  styleSelect.onchange = () => audio.setStyle(styleSelect.value);
  styleRow.append(styleLabel, styleSelect);

  pop.append(muteRow, bgmCtrl.row, sfxCtrl.row, styleRow);
  wrap.append(toggleBtn, pop);
  container.append(wrap);

  function syncUI(st) {
    toggleBtn.textContent = st.muted ? "🔇 静音" : "🔊 音乐";
    muteBtn.textContent = st.muted ? "开启声音" : "一键静音";
    bgmCtrl.input.value = String(Math.round(st.bgmVol * 100));
    bgmCtrl.valEl.textContent = `${Math.round(st.bgmVol * 100)}%`;
    sfxCtrl.input.value = String(Math.round(st.sfxVol * 100));
    sfxCtrl.valEl.textContent = `${Math.round(st.sfxVol * 100)}%`;
    styleSelect.value = st.style;
  }
  syncUI(st0);
  audio.subscribe(syncUI);

  toggleBtn.onclick = (e) => {
    e.stopPropagation();
    pop.hidden = !pop.hidden;
  };
  muteBtn.onclick = (e) => {
    e.stopPropagation();
    audio.toggleMute();
  };
  pop.onclick = (e) => e.stopPropagation();
  document.addEventListener("click", () => { pop.hidden = true; });
}
