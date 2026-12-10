// Web Audio API synthesizer for AutoPack Operations Console:
// 1) Critical-only 5s continuous alarm beep (independent of simulation audio)
// 2) Continuous low gear/motor hum scaled by active conveyor belt speed
// 3) Subtle mechanical click/tick cues for ball dispense and box departure

let audioCtx: AudioContext | null = null

// Critical alarm nodes (independent from Sim Audio)
let activeCritOsc: OscillatorNode | null = null
let activeCritGain: GainNode | null = null

// Mechanical motor hum nodes
let humOscMain: OscillatorNode | null = null
let humOscSub: OscillatorNode | null = null
let humFilter: BiquadFilterNode | null = null
let humGain: GainNode | null = null

let lastDispenseCueMs = 0
let lastDepartCueMs = 0

export interface MotorHumTarget {
  gain: number
  frequencyHz: number
  filterHz: number
}

export function computeMotorHumTarget(
  systemRunning: boolean,
  conveyorSpeedMmS: number,
  simMuted: boolean,
): MotorHumTarget {
  if (!systemRunning || simMuted || !Number.isFinite(conveyorSpeedMmS) || conveyorSpeedMmS <= 0.5) {
    return { gain: 0, frequencyHz: 46, filterHz: 160 }
  }
  const clampedSpeed = Math.max(0, Math.min(200, conveyorSpeedMmS))
  const norm = clampedSpeed / 100
  return {
    gain: Number((0.014 + Math.min(1.4, norm) * 0.026).toFixed(4)),
    frequencyHz: Number((46 + Math.min(1.6, norm) * 30).toFixed(2)),
    filterHz: Number((160 + Math.min(1.8, norm) * 110).toFixed(1)),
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

function ensureHumNodes(ctx: AudioContext): boolean {
  if (humOscMain && humOscSub && humFilter && humGain) return true
  try {
    const mainOsc = ctx.createOscillator()
    const subOsc = ctx.createOscillator()
    const subGain = ctx.createGain()
    const filter = ctx.createBiquadFilter()
    const masterGain = ctx.createGain()

    mainOsc.type = 'triangle'
    mainOsc.frequency.value = 46

    subOsc.type = 'sine'
    subOsc.frequency.value = 23
    subGain.gain.value = 0.55

    filter.type = 'lowpass'
    filter.frequency.value = 160
    filter.Q.value = 1.2

    masterGain.gain.value = 0

    mainOsc.connect(filter)
    subOsc.connect(subGain)
    subGain.connect(filter)
    filter.connect(masterGain)
    masterGain.connect(ctx.destination)

    mainOsc.start()
    subOsc.start()

    humOscMain = mainOsc
    humOscSub = subOsc
    humFilter = filter
    humGain = masterGain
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
    if (humGain && ctx) {
      try {
        humGain.gain.setTargetAtTime(0, ctx.currentTime, 0.05)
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

  if (target.gain <= 0 && !humGain) {
    return
  }

  if (!ensureHumNodes(ctx) || !humOscMain || !humOscSub || !humFilter || !humGain) {
    return
  }

  const now = ctx.currentTime
  humOscMain.frequency.setTargetAtTime(target.frequencyHz, now, 0.08)
  humOscSub.frequency.setTargetAtTime(target.frequencyHz * 0.5, now, 0.08)
  humFilter.frequency.setTargetAtTime(target.filterHz, now, 0.08)
  humGain.gain.setTargetAtTime(target.gain, now, 0.09)
}

export function stopSimAudio(): void {
  const ctx = getOrCreateAudioCtx()
  if (!ctx || !humGain) return
  try {
    humGain.gain.setTargetAtTime(0, ctx.currentTime, 0.05)
  } catch {
    // Ignore
  }
}

export function playBallDispenseCue(simMuted: boolean): void {
  if (simMuted) return
  const nowMs = Date.now()
  if (nowMs - lastDispenseCueMs < 70) return
  lastDispenseCueMs = nowMs

  const ctx = getOrCreateAudioCtx()
  if (!ctx || ctx.state !== 'running') return

  try {
    const now = ctx.currentTime
    const osc = ctx.createOscillator()
    const filter = ctx.createBiquadFilter()
    const gain = ctx.createGain()

    osc.type = 'triangle'
    osc.frequency.setValueAtTime(1180, now)
    osc.frequency.exponentialRampToValueAtTime(520, now + 0.022)

    filter.type = 'bandpass'
    filter.frequency.value = 980
    filter.Q.value = 2.0

    gain.gain.setValueAtTime(0.001, now)
    gain.gain.linearRampToValueAtTime(0.032, now + 0.003)
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.028)

    osc.connect(filter)
    filter.connect(gain)
    gain.connect(ctx.destination)

    osc.start(now)
    osc.stop(now + 0.032)
  } catch {
    // Ignore Web Audio failures
  }
}

export function playBoxDepartCue(simMuted: boolean): void {
  if (simMuted) return
  const nowMs = Date.now()
  if (nowMs - lastDepartCueMs < 160) return
  lastDepartCueMs = nowMs

  const ctx = getOrCreateAudioCtx()
  if (!ctx || ctx.state !== 'running') return

  try {
    const now = ctx.currentTime
    const osc = ctx.createOscillator()
    const gain = ctx.createGain()

    osc.type = 'triangle'
    osc.frequency.setValueAtTime(210, now)
    osc.frequency.exponentialRampToValueAtTime(86, now + 0.048)

    gain.gain.setValueAtTime(0.001, now)
    gain.gain.linearRampToValueAtTime(0.05, now + 0.004)
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.055)

    osc.connect(gain)
    gain.connect(ctx.destination)

    osc.start(now)
    osc.stop(now + 0.06)
  } catch {
    // Ignore Web Audio failures
  }
}
