// Web Audio API synthesizer for AutoPack Operations Console:
// 1) Critical-only 5s continuous alarm beep (independent of simulation audio)
// 2) Audible laptop-speaker conveyor & electric motor hum (145 Hz, 220 Hz, 330 Hz harmonics + 260-550 Hz roller-belt whir)
// 3) Soft damped pneumatic hopper dispense cue (>= 300ms rate-limit) and low-passed diverter/transfer thump

let audioCtx: AudioContext | null = null

export const DISPENSE_CUE_COOLDOWN_MS = 320
export const BOX_TRANSFER_CUE_COOLDOWN_MS = 320

// Critical alarm nodes (independent from Sim Audio)
let activeCritOsc: OscillatorNode | null = null
let activeCritGain: GainNode | null = null

// Industrial conveyor motor hum + roller-belt whir nodes
let humOscMain: OscillatorNode | null = null
let humOscHarmonic: OscillatorNode | null = null
let humHarmonicGain: GainNode | null = null
let humOscThird: OscillatorNode | null = null
let humThirdGain: GainNode | null = null
let humFilterPrimary: BiquadFilterNode | null = null
let humFilterSecondary: BiquadFilterNode | null = null
let humSubGain: GainNode | null = null

let beltNoiseSrc: AudioBufferSourceNode | null = null
let beltBandpass: BiquadFilterNode | null = null
let beltLowpass: BiquadFilterNode | null = null
let beltModGain: GainNode | null = null
let beltLfo: OscillatorNode | null = null
let beltLfoDepth: GainNode | null = null
let beltSubGain: GainNode | null = null

let simMasterGain: GainNode | null = null

let cachedSoftNoiseBuffer: AudioBuffer | null = null

let lastDispenseCueMs = 0
let lastDepartCueMs = 0

export interface MotorHumTarget {
  gain: number
  frequencyHz: number
  harmonicHz: number
  thirdHarmonicHz: number
  filterHz: number
  beltRumbleGain: number
  beltRumbleHz: number
  modulationHz: number
}

export function computeMotorHumTarget(
  systemRunning: boolean,
  conveyorSpeedMmS: number,
  simMuted: boolean,
): MotorHumTarget {
  if (!systemRunning || simMuted || !Number.isFinite(conveyorSpeedMmS) || conveyorSpeedMmS <= 0.5) {
    return {
      gain: 0,
      frequencyHz: 145,
      harmonicHz: 220,
      thirdHarmonicHz: 330,
      filterHz: 520,
      beltRumbleGain: 0,
      beltRumbleHz: 260,
      modulationHz: 0,
    }
  }
  const clampedSpeed = Math.max(0, Math.min(200, conveyorSpeedMmS))
  const ratio = Math.min(1, clampedSpeed / 160)

  return {
    gain: Number((0.10 + ratio * 0.08).toFixed(4)),
    frequencyHz: Number((145 + ratio * 20).toFixed(2)),
    harmonicHz: Number((220 + ratio * 28).toFixed(2)),
    thirdHarmonicHz: Number((330 + ratio * 40).toFixed(2)),
    filterHz: Number((480 + ratio * 200).toFixed(1)),
    beltRumbleGain: Number((0.045 + ratio * 0.035).toFixed(4)),
    beltRumbleHz: Number((260 + ratio * 290).toFixed(1)),
    modulationHz: Number((1.6 + ratio * 2.4).toFixed(2)),
  }
}

export function getOrCreateAudioCtx(): AudioContext | null {
  try {
    if (!audioCtx) {
      const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext
      if (!Ctx) return null
      audioCtx = new Ctx()
    }
    return audioCtx
  } catch {
    return null
  }
}

export async function unlockAudioContext(): Promise<AudioContext | null> {
  const ctx = getOrCreateAudioCtx()
  if (!ctx) return null
  if (ctx.state === 'suspended') {
    try {
      await ctx.resume()
    } catch {
      // Browser blocked resume without user gesture
    }
  }
  return ctx
}

export function stopCriticalContinuousBeep(): void {
  if (activeCritOsc) {
    try {
      activeCritOsc.stop()
    } catch {
      // Ignore already stopped
    }
    try {
      activeCritOsc.disconnect()
    } catch {
      // Ignore disconnect error
    }
    activeCritOsc = null
  }
  if (activeCritGain) {
    try {
      activeCritGain.disconnect()
    } catch {
      // Ignore disconnect error
    }
    activeCritGain = null
  }
}

export async function playCriticalContinuousBeep(volume: number = 0.35): Promise<void> {
  try {
    const ctx = await unlockAudioContext()
    if (!ctx || ctx.state !== 'running') return
    stopCriticalContinuousBeep()
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()
    osc.type = 'sine'
    osc.frequency.value = 780
    const now = ctx.currentTime
    const clampedVol = Math.max(0.05, Math.min(1.0, volume))
    gain.gain.setValueAtTime(0.001, now)
    gain.gain.linearRampToValueAtTime(clampedVol, now + 0.03)
    gain.gain.setValueAtTime(clampedVol, now + 4.95)
    gain.gain.linearRampToValueAtTime(0.001, now + 5.0)
    osc.connect(gain)
    gain.connect(ctx.destination)
    osc.start(now)
    osc.stop(now + 5.0)
    activeCritOsc = osc
    activeCritGain = gain
    osc.onended = () => {
      if (activeCritOsc === osc) {
        activeCritOsc = null
        activeCritGain = null
      }
    }
  } catch {
    // Web Audio unavailable
  }
}

function getSoftNoiseBuffer(ctx: AudioContext): AudioBuffer {
  if (cachedSoftNoiseBuffer && cachedSoftNoiseBuffer.sampleRate === ctx.sampleRate) {
    return cachedSoftNoiseBuffer
  }
  const length = Math.max(1, Math.floor(ctx.sampleRate * 2))
  const buffer = ctx.createBuffer(1, length, ctx.sampleRate)
  const data = buffer.getChannelData(0)
  // Smooth random walk / pink-weighted texture without harsh transients
  let last = 0
  for (let i = 0; i < length; i++) {
    const white = Math.random() * 2 - 1
    last = (last + 0.14 * white) / 1.14
    data[i] = Math.max(-1, Math.min(1, last * 2.8))
  }
  cachedSoftNoiseBuffer = buffer
  return buffer
}

function ensureHumNodes(ctx: AudioContext): boolean {
  if (
    humOscMain &&
    humOscHarmonic &&
    humHarmonicGain &&
    humOscThird &&
    humThirdGain &&
    humFilterPrimary &&
    humFilterSecondary &&
    humSubGain &&
    beltNoiseSrc &&
    beltBandpass &&
    beltLowpass &&
    beltModGain &&
    beltLfo &&
    beltLfoDepth &&
    beltSubGain &&
    simMasterGain
  ) {
    return true
  }

  try {
    const masterGain = ctx.createGain()
    masterGain.gain.value = 0
    masterGain.connect(ctx.destination)

    // Layer 1: Warm electric motor hum in laptop-speaker audible range (145 Hz + 220 Hz + 330 Hz)
    const mainOsc = ctx.createOscillator()
    const harmonicOsc = ctx.createOscillator()
    const harmonicGain = ctx.createGain()
    const thirdOsc = ctx.createOscillator()
    const thirdGain = ctx.createGain()
    const filter1 = ctx.createBiquadFilter()
    const filter2 = ctx.createBiquadFilter()
    const subHumGain = ctx.createGain()

    mainOsc.type = 'sine'
    mainOsc.frequency.value = 145

    harmonicOsc.type = 'triangle'
    harmonicOsc.frequency.value = 220
    harmonicGain.gain.value = 0.36

    thirdOsc.type = 'sine'
    thirdOsc.frequency.value = 330
    thirdGain.gain.value = 0.2

    filter1.type = 'lowpass'
    filter1.frequency.value = 520
    filter1.Q.value = 0.707

    filter2.type = 'lowpass'
    filter2.frequency.value = 680
    filter2.Q.value = 0.707

    subHumGain.gain.value = 0.68

    mainOsc.connect(filter1)
    harmonicOsc.connect(harmonicGain)
    harmonicGain.connect(filter1)
    thirdOsc.connect(thirdGain)
    thirdGain.connect(filter1)
    filter1.connect(filter2)
    filter2.connect(subHumGain)
    subHumGain.connect(masterGain)

    mainOsc.start()
    harmonicOsc.start()
    thirdOsc.start()

    // Layer 2: Gentle band-pass filtered 260-550 Hz mechanical roller-belt whir
    const noiseSrc = ctx.createBufferSource()
    noiseSrc.buffer = getSoftNoiseBuffer(ctx)
    noiseSrc.loop = true

    const bp = ctx.createBiquadFilter()
    bp.type = 'bandpass'
    bp.frequency.value = 260
    bp.Q.value = 1.15

    const lp = ctx.createBiquadFilter()
    lp.type = 'lowpass'
    lp.frequency.value = 820
    lp.Q.value = 0.707

    const modGain = ctx.createGain()
    modGain.gain.value = 0.85

    const lfo = ctx.createOscillator()
    lfo.type = 'sine'
    lfo.frequency.value = 1.8

    const lfoDepth = ctx.createGain()
    lfoDepth.gain.value = 0.15

    const subBeltGain = ctx.createGain()
    subBeltGain.gain.value = 0.55

    noiseSrc.connect(bp)
    bp.connect(lp)
    lp.connect(modGain)
    lfo.connect(lfoDepth)
    lfoDepth.connect(modGain.gain)
    modGain.connect(subBeltGain)
    subBeltGain.connect(masterGain)

    noiseSrc.start()
    lfo.start()

    humOscMain = mainOsc
    humOscHarmonic = harmonicOsc
    humHarmonicGain = harmonicGain
    humOscThird = thirdOsc
    humThirdGain = thirdGain
    humFilterPrimary = filter1
    humFilterSecondary = filter2
    humSubGain = subHumGain

    beltNoiseSrc = noiseSrc
    beltBandpass = bp
    beltLowpass = lp
    beltModGain = modGain
    beltLfo = lfo
    beltLfoDepth = lfoDepth
    beltSubGain = subBeltGain

    simMasterGain = masterGain
    return true
  } catch {
    return false
  }
}

export function updateConveyorHum(params: {
  systemRunning: boolean
  conveyorSpeedMmS: number
  simMuted: boolean
}): void {
  const ctx = getOrCreateAudioCtx()
  if (!ctx || ctx.state !== 'running') {
    if (ctx) {
      try {
        simMasterGain?.gain.setTargetAtTime(0, ctx.currentTime, 0.05)
      } catch {
        // Ignore
      }
    }
    return
  }

  const target = computeMotorHumTarget(
    params.systemRunning,
    params.conveyorSpeedMmS,
    params.simMuted,
  )

  if (target.gain <= 0 && !simMasterGain) {
    return
  }

  if (
    !ensureHumNodes(ctx) ||
    !humOscMain ||
    !humOscHarmonic ||
    !humOscThird ||
    !humFilterPrimary ||
    !humFilterSecondary ||
    !beltBandpass ||
    !beltLfo ||
    !simMasterGain
  ) {
    return
  }

  const now = ctx.currentTime
  humOscMain.frequency.setTargetAtTime(target.frequencyHz, now, 0.09)
  humOscHarmonic.frequency.setTargetAtTime(target.harmonicHz, now, 0.09)
  humOscThird.frequency.setTargetAtTime(target.thirdHarmonicHz, now, 0.09)
  humFilterPrimary.frequency.setTargetAtTime(target.filterHz, now, 0.09)
  humFilterSecondary.frequency.setTargetAtTime(Math.min(900, target.filterHz * 1.25), now, 0.09)

  beltBandpass.frequency.setTargetAtTime(target.beltRumbleHz, now, 0.09)
  if (target.modulationHz > 0) {
    beltLfo.frequency.setTargetAtTime(target.modulationHz, now, 0.1)
  }

  simMasterGain.gain.setTargetAtTime(target.gain, now, 0.09)
}

export const updateMotorHum = updateConveyorHum

export function stopSimAudio(): void {
  const ctx = getOrCreateAudioCtx()
  if (!ctx) return
  try {
    simMasterGain?.gain.setTargetAtTime(0, ctx.currentTime, 0.05)
  } catch {
    // Ignore
  }
}

export async function playMotorEngageCue(): Promise<void> {
  try {
    const ctx = await unlockAudioContext()
    if (!ctx || ctx.state !== 'running') return

    const now = ctx.currentTime

    // Subtle ~150ms mechanical motor-engage whir (soft filtered noise + low harmonic spin-up)
    const noiseSrc = ctx.createBufferSource()
    noiseSrc.buffer = getSoftNoiseBuffer(ctx)

    const bp = ctx.createBiquadFilter()
    bp.type = 'bandpass'
    bp.frequency.setValueAtTime(280, now)
    bp.frequency.exponentialRampToValueAtTime(440, now + 0.14)
    bp.Q.value = 1.3

    const lp = ctx.createBiquadFilter()
    lp.type = 'lowpass'
    lp.frequency.value = 680
    lp.Q.value = 0.7

    const noiseGain = ctx.createGain()
    noiseGain.gain.setValueAtTime(0.0001, now)
    noiseGain.gain.linearRampToValueAtTime(0.085, now + 0.025)
    noiseGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.15)

    noiseSrc.connect(bp)
    bp.connect(lp)
    lp.connect(noiseGain)
    noiseGain.connect(ctx.destination)
    noiseSrc.start(now, Math.random() * 0.5, 0.16)

    const osc = ctx.createOscillator()
    const oscFilter = ctx.createBiquadFilter()
    const oscGain = ctx.createGain()

    osc.type = 'triangle'
    osc.frequency.setValueAtTime(145, now)
    osc.frequency.exponentialRampToValueAtTime(215, now + 0.12)

    oscFilter.type = 'lowpass'
    oscFilter.frequency.value = 520
    oscFilter.Q.value = 0.707

    oscGain.gain.setValueAtTime(0.0001, now)
    oscGain.gain.linearRampToValueAtTime(0.065, now + 0.02)
    oscGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.15)

    osc.connect(oscFilter)
    oscFilter.connect(oscGain)
    oscGain.connect(ctx.destination)
    osc.start(now)
    osc.stop(now + 0.16)
  } catch {
    // Ignore Web Audio failures
  }
}

export function playBallDispenseCue(simMuted: boolean, nowMs: number = Date.now()): void {
  if (simMuted) return
  if (nowMs - lastDispenseCueMs < DISPENSE_CUE_COOLDOWN_MS) return
  lastDispenseCueMs = nowMs

  const ctx = getOrCreateAudioCtx()
  if (!ctx || ctx.state !== 'running') return

  try {
    const now = ctx.currentTime

    // Soft pneumatic air release (bandpass-filtered noise with smooth ramp)
    const airSrc = ctx.createBufferSource()
    airSrc.buffer = getSoftNoiseBuffer(ctx)

    const airBp = ctx.createBiquadFilter()
    airBp.type = 'bandpass'
    airBp.frequency.value = 820
    airBp.Q.value = 1.4

    const airLp = ctx.createBiquadFilter()
    airLp.type = 'lowpass'
    airLp.frequency.value = 1500
    airLp.Q.value = 0.7

    const airGain = ctx.createGain()
    airGain.gain.setValueAtTime(0.0001, now)
    airGain.gain.linearRampToValueAtTime(0.055, now + 0.012)
    airGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.068)

    airSrc.connect(airBp)
    airBp.connect(airLp)
    airLp.connect(airGain)
    airGain.connect(ctx.destination)

    airSrc.start(now, Math.random() * 0.8, 0.075)

    // Soft damped mechanical roller/gate settle
    const bodyOsc = ctx.createOscillator()
    const bodyFilter = ctx.createBiquadFilter()
    const bodyGain = ctx.createGain()

    bodyOsc.type = 'sine'
    bodyOsc.frequency.setValueAtTime(210, now)
    bodyOsc.frequency.exponentialRampToValueAtTime(145, now + 0.05)

    bodyFilter.type = 'lowpass'
    bodyFilter.frequency.value = 380
    bodyFilter.Q.value = 0.7

    bodyGain.gain.setValueAtTime(0.0001, now)
    bodyGain.gain.linearRampToValueAtTime(0.05, now + 0.008)
    bodyGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.062)

    bodyOsc.connect(bodyFilter)
    bodyFilter.connect(bodyGain)
    bodyGain.connect(ctx.destination)

    bodyOsc.start(now)
    bodyOsc.stop(now + 0.068)
  } catch {
    // Ignore Web Audio failures
  }
}

export function playBoxDepartCue(simMuted: boolean, nowMs: number = Date.now()): void {
  if (simMuted) return
  if (nowMs - lastDepartCueMs < BOX_TRANSFER_CUE_COOLDOWN_MS) return
  lastDepartCueMs = nowMs

  const ctx = getOrCreateAudioCtx()
  if (!ctx || ctx.state !== 'running') return

  try {
    const now = ctx.currentTime
    const osc = ctx.createOscillator()
    const filter = ctx.createBiquadFilter()
    const gain = ctx.createGain()

    // Subtle low-passed mechanical relay / roller diverter thump (190 -> 135 Hz)
    osc.type = 'triangle'
    osc.frequency.setValueAtTime(190, now)
    osc.frequency.exponentialRampToValueAtTime(135, now + 0.07)

    filter.type = 'lowpass'
    filter.frequency.value = 340
    filter.Q.value = 0.8

    gain.gain.setValueAtTime(0.0001, now)
    gain.gain.linearRampToValueAtTime(0.065, now + 0.01)
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.09)

    osc.connect(filter)
    filter.connect(gain)
    gain.connect(ctx.destination)

    osc.start(now)
    osc.stop(now + 0.095)
  } catch {
    // Ignore Web Audio failures
  }
}
