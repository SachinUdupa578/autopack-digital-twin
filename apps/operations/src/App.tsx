import { useState, useEffect, useCallback, useRef } from 'react'
import { User, onAuthStateChanged } from 'firebase/auth'
import { auth } from './firebase'
import { apiFetch, connectTwinWebSocket, WsConnectionStatus } from './api/client'
import LoginModal from './components/auth/LoginModal'
import Factory3DView from './components/factory/Factory3DView'
import DigitalTwin3DView from './components/twin/DigitalTwin3DView'
import PathEditor from './components/editors/PathEditor'
import CadEditor from './components/editors/CadEditor'
import CadAssemblyManager from './components/cad/CadAssemblyManager'
import MachineHealth from './components/health/MachineHealth'
import AgentsDashboard from './components/agents/AgentsDashboard'

// ─── Web Audio API CRITICAL-only alarm synthesizer (ONE continuous 5-second beep) ───
let audioCtx: AudioContext | null = null
let activeOsc: OscillatorNode | null = null
let activeGain: GainNode | null = null

function getOrCreateAudioCtx(): AudioContext | null {
  try {
    if (!audioCtx) {
      const Ctx = window.AudioContext || (window as any).webkitAudioContext
      if (!Ctx) return null
      audioCtx = new Ctx()
    }
    return audioCtx
  } catch {
    return null
  }
}

async function unlockAudioContext(): Promise<AudioContext | null> {
  const ctx = getOrCreateAudioCtx()
  if (!ctx) return null
  if (ctx.state === 'suspended') {
    try {
      await ctx.resume()
    } catch {
      // Browser blocked resume without active gesture
    }
  }
  return ctx
}

function stopCriticalContinuousBeep() {
  if (activeOsc) {
    try {
      activeOsc.stop()
    } catch {
      // Ignore already stopped
    }
    try {
      activeOsc.disconnect()
    } catch {
      // Ignore disconnect error
    }
    activeOsc = null
  }
  if (activeGain) {
    try {
      activeGain.disconnect()
    } catch {
      // Ignore disconnect error
    }
    activeGain = null
  }
}

async function playCriticalContinuousBeep(volume: number = 0.35) {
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
    activeOsc = osc
    activeGain = gain
    osc.onended = () => {
      if (activeOsc === osc) {
        activeOsc = null
        activeGain = null
      }
    }
  } catch {
    // Web Audio unavailable in headless environment without user gesture
  }
}

interface Hopper {
  hopper_id: string
  line: number
  position: number
  product: string
  capacity: number
  available_balls: number
  cad_component_id?: string
}

interface Order {
  order_id: string
  items: Record<string, number>
  order_type: string
  total_paise: number
  state: string
  customer_status?: string
  batch_id?: string | null
  box_id?: string | null
  created_at: number
}

interface ScenarioResult {
  scenario_id: string
  agent: string
  total_orders: number
  on_time_percentage: number
  average_cycle_time_s: number
  thermal_trips: number
}

const PRODUCT_COLORS: Record<string, string> = {
  P1: '#ef4444',
  P2: '#eab308',
  P3: '#3b82f6',
  P4: '#22c55e',
}

type NavTab =
  | 'overview'
  | 'factory'
  | 'twin'
  | 'health'
  | 'schedule'
  | 'agents'
  | 'orders'
  | 'inventory'
  | 'alarms'
  | 'scenarios'
  | 'cad_manager'
  | 'path_graph'
  | 'diagnostics'

export default function App() {
  const [currentUser, setCurrentUser] = useState<User | null>(null)
  const [currentRole, setCurrentRole] = useState<string | null>(null)
  const [isLoginModalOpen, setIsLoginModalOpen] = useState<boolean>(false)
  const [mobileMenuOpen, setMobileMenuOpen] = useState<boolean>(false)

  const [wsStatus, setWsStatus] = useState<WsConnectionStatus>('DISCONNECTED')
  const [lastFrameAtMs, setLastFrameAtMs] = useState<number>(0)
  const [apiConnected, setApiConnected] = useState<boolean>(true)
  const [apiError, setApiError] = useState<string | null>(null)

  // System lifecycle & readiness
  const [systemState, setSystemState] = useState<string>('STOPPED')
  const [readiness, setReadiness] = useState<any>(null)
  const [systemStarting, setSystemStarting] = useState(false)
  const [systemStopping, setSystemStopping] = useState(false)

  // Alarm & Protection
  const [alarms, setAlarms] = useState<any[]>([])
  const [protectionStatus, setProtectionStatus] = useState<any>({ protected_assets: [], audit_history: [] })
  const [unacknowledgedCount, setUnacknowledgedCount] = useState(0)
  const [alarmSeverityFilter, setAlarmSeverityFilter] = useState<string>('ALL')
  const [audioEnabled, setAudioEnabled] = useState(false)
  const [audioMuted, setAudioMuted] = useState(false)
  const [audioVolume, setAudioVolume] = useState(0.35)
  const audioEnabledRef = useRef(false)
  const audioMutedRef = useRef(false)
  const audioVolumeRef = useRef(0.35)
  const seenCriticalAlarmIds = useRef<Set<string>>(new Set())
  const audioSeededRef = useRef(false)

  useEffect(() => {
    audioEnabledRef.current = audioEnabled
  }, [audioEnabled])

  useEffect(() => {
    audioMutedRef.current = audioMuted
    if (audioMuted) stopCriticalContinuousBeep()
  }, [audioMuted])

  useEffect(() => {
    audioVolumeRef.current = audioVolume
  }, [audioVolume])

  // Unlock Web Audio automatically on first user gesture so critical alarms always sound reliably
  useEffect(() => {
    const handleFirstGesture = () => {
      unlockAudioContext().then((ctx) => {
        if (ctx && ctx.state === 'running' && !audioEnabledRef.current) {
          audioEnabledRef.current = true
          setAudioEnabled(true)
        }
      })
    }
    window.addEventListener('pointerdown', handleFirstGesture, { passive: true })
    window.addEventListener('keydown', handleFirstGesture, { passive: true })
    return () => {
      window.removeEventListener('pointerdown', handleFirstGesture)
      window.removeEventListener('keydown', handleFirstGesture)
    }
  }, [])

  const [activeTab, setActiveTab] = useState<NavTab>('overview')
  const [hoppers, setHoppers] = useState<Hopper[]>([])
  const [invSummary, setInvSummary] = useState<any>(null)
  const [orders, setOrders] = useState<Order[]>([])
  const [orderViewFilter, setOrderViewFilter] = useState<'active' | 'completed' | 'all'>('all')
  const [deliveries, setDeliveries] = useState<any[]>([])
  const [twinState, setTwinState] = useState<any>(null)
  const [simState, setSimState] = useState<any>(null)
  const [agentsLive, setAgentsLive] = useState<any>(null)
  const [twinCommands, setTwinCommands] = useState<any[]>([])
  const [telemetrySnap, setTelemetrySnap] = useState<any>(null)
  const [rlTrainStatus, setRlTrainStatus] = useState<any>(null)

  // Operating conditions
  const [ambientTemp, setAmbientTemp] = useState<number>(25.0)
  const [dispenseRate, setDispenseRate] = useState<number>(10.0)
  const [conveyorSpeed, setConveyorSpeed] = useState<number>(50.0)
  const [motorTau, setMotorTau] = useState<number>(300.0)
  const [motorDeltaTMax, setMotorDeltaTMax] = useState<number>(60.0)
  const [conditionsStatus, setConditionsStatus] = useState<string | null>(null)

  // Scenarios
  const [scenarioCatalog, setScenarioCatalog] = useState<any[]>([])
  const [scenarioCategory, setScenarioCategory] = useState<string>('all')
  const [scenarioTargets, setScenarioTargets] = useState<Record<string, string>>({})
  const [liveScenarioStatus, setLiveScenarioStatus] = useState<any>(null)
  const [liveScenarioMsg, setLiveScenarioMsg] = useState<string | null>(null)
  const [scenarioResult, setScenarioResult] = useState<ScenarioResult | null>(null)
  const [isRunningScenario, setIsRunningScenario] = useState<boolean>(false)

  const isAdmin = currentRole === 'admin'
  const canWriteOps = currentRole === 'operator' || currentRole === 'admin'
  const isAuthorizedOps = Boolean(currentUser && ['viewer', 'evaluator', 'operator', 'admin'].includes(currentRole || ''))

  // Auth state listener
  useEffect(() => {
    const unsubscribe = onAuthStateChanged(auth, async (user) => {
      if (user) {
        try {
          const profile = await apiFetch<{ role: string }>('/auth/me')
          const role = (profile?.role || 'customer').toLowerCase()
          setCurrentUser(user)
          setCurrentRole(role)
          if (!['viewer', 'evaluator', 'operator', 'admin'].includes(role)) {
            setIsLoginModalOpen(true)
          }
        } catch (err: any) {
          setCurrentUser(user)
          setCurrentRole(null)
          setApiError(err?.message || 'Unable to verify operations role.')
          setIsLoginModalOpen(true)
        }
      } else {
        setCurrentUser(null)
        setCurrentRole(null)
        setWsStatus('DISCONNECTED')
        setIsLoginModalOpen(true)
      }
    })
    return () => unsubscribe()
  }, [])

  // Live WebSocket /ws/state
  useEffect(() => {
    let cleanupWs: (() => void) | undefined
    if (isAuthorizedOps) {
      cleanupWs = connectTwinWebSocket({
        onStateUpdate: (state) => {
          setTwinState(state)
          setLastFrameAtMs(Date.now())
          if (state.system_state) setSystemState(state.system_state)
          if (state.active_scenario !== undefined) {
            setLiveScenarioStatus((prev: any) => ({
              ...(prev || {}),
              active_scenario: state.active_scenario,
              has_active: Boolean(state.active_scenario),
            }))
          }
          const aSum = state.alarms_summary
          if (aSum) {
            if (aSum.critical_active === 0) {
              stopCriticalContinuousBeep()
            } else if (
              audioSeededRef.current &&
              aSum.latest_critical?.alarm_id &&
              !seenCriticalAlarmIds.current.has(aSum.latest_critical.alarm_id)
            ) {
              seenCriticalAlarmIds.current.add(aSum.latest_critical.alarm_id)
              if (audioEnabledRef.current && !audioMutedRef.current) {
                playCriticalContinuousBeep(audioVolumeRef.current)
              }
            }
          }
        },
        onStatusChange: (status) => setWsStatus(status),
        onGapDetected: () => {
          apiFetch('/telemetry/snapshot').then((d) => setTelemetrySnap(d)).catch(() => {})
        },
      })
    }
    return () => {
      if (cleanupWs) cleanupWs()
    }
  }, [isAuthorizedOps])

  const fetchState = useCallback(async () => {
    if (!isAuthorizedOps) return

    const results = await Promise.allSettled([
      apiFetch('/system/status'),
      apiFetch('/system/readiness'),
      apiFetch('/system/simulation/state'),
      apiFetch('/alarms'),
      apiFetch('/alarms/protection'),
      apiFetch('/scenarios/presets'),
      apiFetch('/scenarios/live'),
      apiFetch('/sessions/active'),
      apiFetch('/inventory/hoppers'),
      apiFetch('/inventory/summary'),
      apiFetch('/orders'),
      apiFetch('/orders/history/deliveries?limit=50'),
      apiFetch('/agents/overview'),
      apiFetch('/twin/state'),
      apiFetch('/twin/commands?limit=25'),
      apiFetch('/telemetry/snapshot'),
      apiFetch('/agents/rl/status'),
    ])

    const [
      rSys,
      rReady,
      rSim,
      rAlarms,
      rProt,
      rPresets,
      rLiveScen,
      rSess,
      rHoppers,
      rInvSum,
      rOrders,
      rDeliv,
      rAgents,
      rTwin,
      rTwinCmds,
      rSnap,
      rRl,
    ] = results

    if (rSys.status === 'fulfilled') {
      setApiConnected(true)
      setApiError(null)
      if (rSys.value?.state) setSystemState(rSys.value.state)
    } else {
      setApiConnected(false)
      setApiError(rSys.reason?.message || 'Backend API unreachable')
    }

    if (rReady.status === 'fulfilled') setReadiness(rReady.value)
    if (rSim.status === 'fulfilled') setSimState(rSim.value)

    if (rAlarms.status === 'fulfilled' && Array.isArray(rAlarms.value)) {
      const d = rAlarms.value
      setAlarms(d)
      const active = d.filter((a: any) => a.state === 'ACTIVE')
      setUnacknowledgedCount(active.length)

      const activeCriticals = active.filter((a: any) => a.severity === 'CRITICAL')
      const activeCritIds = new Set(activeCriticals.map((a: any) => a.alarm_id))
      // Prune cleared/acknowledged IDs so a re-triggered alarm of the same type plays cleanly
      Array.from(seenCriticalAlarmIds.current).forEach((id) => {
        if (!activeCritIds.has(id)) seenCriticalAlarmIds.current.delete(id)
      })
      if (activeCriticals.length === 0) {
        stopCriticalContinuousBeep()
      }
      if (!audioSeededRef.current) {
        activeCriticals.forEach((a: any) => seenCriticalAlarmIds.current.add(a.alarm_id))
        audioSeededRef.current = true
      } else {
        const newlyRaisedCrit = activeCriticals.find((a: any) => !seenCriticalAlarmIds.current.has(a.alarm_id))
        activeCriticals.forEach((a: any) => seenCriticalAlarmIds.current.add(a.alarm_id))
        if (newlyRaisedCrit && audioEnabledRef.current && !audioMutedRef.current) {
          playCriticalContinuousBeep(audioVolumeRef.current)
        }
      }
    }

    if (rProt.status === 'fulfilled' && rProt.value) setProtectionStatus(rProt.value)
    if (rPresets.status === 'fulfilled' && Array.isArray(rPresets.value)) setScenarioCatalog(rPresets.value)
    if (rLiveScen.status === 'fulfilled') setLiveScenarioStatus(rLiveScen.value)

    if (rSess.status === 'fulfilled') {
      const c = rSess.value?.conditions
      if (c) {
        if (c.ambient_temperature_c?.value != null) setAmbientTemp(c.ambient_temperature_c.value)
        if (c.dispense_rate_balls_per_s?.value != null) setDispenseRate(c.dispense_rate_balls_per_s.value)
        if (c.conveyor_speed_mm_per_s?.value != null) setConveyorSpeed(c.conveyor_speed_mm_per_s.value)
        if (c.motor_time_constant_s?.value != null) setMotorTau(c.motor_time_constant_s.value)
        if (c.motor_delta_t_max_c?.value != null) setMotorDeltaTMax(c.motor_delta_t_max_c.value)
      }
    }

    if (rHoppers.status === 'fulfilled' && Array.isArray(rHoppers.value)) setHoppers(rHoppers.value)
    if (rInvSum.status === 'fulfilled') setInvSummary(rInvSum.value)
    if (rOrders.status === 'fulfilled' && Array.isArray(rOrders.value)) setOrders(rOrders.value)
    if (rDeliv.status === 'fulfilled' && Array.isArray(rDeliv.value)) setDeliveries(rDeliv.value)
    if (rAgents.status === 'fulfilled') setAgentsLive(rAgents.value)
    if (rTwin.status === 'fulfilled') setTwinState(rTwin.value)
    if (rTwinCmds.status === 'fulfilled' && Array.isArray(rTwinCmds.value)) setTwinCommands(rTwinCmds.value)
    if (rSnap.status === 'fulfilled') setTelemetrySnap(rSnap.value)
    if (rRl.status === 'fulfilled') setRlTrainStatus(rRl.value)
  }, [isAuthorizedOps])

  useEffect(() => {
    fetchState()
    const interval = setInterval(fetchState, 2000)
    return () => clearInterval(interval)
  }, [fetchState])

  const startSystem = async () => {
    setSystemStarting(true)
    setApiError(null)
    try {
      const res = await apiFetch('/system/start', { method: 'POST' })
      if (res?.state) setSystemState(res.state)
      await fetchState()
    } catch (err: any) {
      setApiError(`System start rejected: ${err.message}`)
    } finally {
      setSystemStarting(false)
    }
  }

  const pauseSystem = async () => {
    try {
      await apiFetch('/system/pause', { method: 'POST' })
      setSystemState('PAUSED')
      await fetchState()
    } catch (err: any) {
      setApiError(`Pause failed: ${err.message}`)
    }
  }

  const resumeSystem = async () => {
    try {
      await apiFetch('/system/resume', { method: 'POST' })
      setSystemState('RUNNING')
      await fetchState()
    } catch (err: any) {
      setApiError(`Resume failed: ${err.message}`)
    }
  }

  const stopSystem = async () => {
    setSystemStopping(true)
    try {
      await apiFetch('/system/stop', { method: 'POST' })
      setSystemState('STOPPED')
      await fetchState()
    } catch (err: any) {
      setApiError(`System stop failed: ${err.message}`)
    } finally {
      setSystemStopping(false)
    }
  }

  const applyLiveScenario = async (scenarioId: string, targetAssetId?: string) => {
    setLiveScenarioMsg(null)
    // Unlock AudioContext directly inside the user click gesture so critical alarms always beep
    await unlockAudioContext()
    if (!audioEnabledRef.current) {
      audioEnabledRef.current = true
      setAudioEnabled(true)
    }
    try {
      const res = await apiFetch('/scenarios/live/apply', {
        method: 'POST',
        body: JSON.stringify({ scenario_id: scenarioId, target_asset_id: targetAssetId }),
      })
      setLiveScenarioMsg(`Activated: ${res.active_scenario?.name || res.recovery_applied}`)
      await fetchState()
    } catch (err: any) {
      setLiveScenarioMsg(`Rejected: ${err.message}`)
    }
  }

  const restoreLiveScenario = async () => {
    setLiveScenarioMsg(null)
    stopCriticalContinuousBeep()
    try {
      const res = await apiFetch('/scenarios/live/restore', { method: 'POST' })
      setLiveScenarioMsg(`Restored baseline (${res.restored_scenario || 'none'})`)
      await fetchState()
    } catch (err: any) {
      setLiveScenarioMsg(`Restore failed: ${err.message}`)
    }
  }

  const approveAssetRestart = async (assetId: string) => {
    try {
      await apiFetch(`/alarms/assets/${encodeURIComponent(assetId)}/approve-restart`, { method: 'POST' })
      fetchState()
    } catch (err: any) {
      setApiError(`Restart approval blocked: ${err.message}`)
    }
  }

  const saveOperatingConditions = async () => {
    setConditionsStatus(null)
    try {
      const pairs: Array<[string, number]> = [
        ['ambient_temperature_c', ambientTemp],
        ['dispense_rate_balls_per_s', dispenseRate],
        ['conveyor_speed_mm_per_s', conveyorSpeed],
        ['motor_time_constant_s', motorTau],
        ['motor_delta_t_max_c', motorDeltaTMax],
      ]
      for (const [name, value] of pairs) {
        await apiFetch('/sessions/conditions', {
          method: 'POST',
          body: JSON.stringify({ name, value }),
        })
      }
      setConditionsStatus('Saved and applied directly to physics simulation.')
    } catch (err: any) {
      setConditionsStatus(`Failed: ${err.message}`)
    }
  }

  const runWhatIfScenario = async (presetId: string) => {
    setIsRunningScenario(true)
    try {
      const data = await apiFetch('/scenarios/run', {
        method: 'POST',
        body: JSON.stringify({
          preset_id: presetId,
          agent_id: 'rule_based',
          ambient_temp_c: ambientTemp,
          order_count: 20,
        }),
      })
      setScenarioResult(data)
    } catch (err: any) {
      setApiError(`Shadow scenario failed: ${err.message}`)
    } finally {
      setIsRunningScenario(false)
    }
  }

  const ackAlarm = async (alarm_id: string) => {
    stopCriticalContinuousBeep()
    try {
      await apiFetch(`/alarms/${alarm_id}/ack`, { method: 'POST' })
      await fetchState()
    } catch (err: any) {
      setApiError(err?.message || 'Acknowledge alarm failed')
    }
  }

  const clearAlarm = async (alarm_id: string) => {
    stopCriticalContinuousBeep()
    try {
      await apiFetch(`/alarms/${alarm_id}/clear`, { method: 'POST' })
      await fetchState()
    } catch (err: any) {
      setApiError(err?.message || 'Clear alarm failed')
    }
  }

  const totalHopperBalls = hoppers.length > 0 ? hoppers.reduce((s, h) => s + h.available_balls, 0) : null
  const telemetryAgeS = lastFrameAtMs > 0 ? Math.max(0, Math.round((Date.now() - lastFrameAtMs) / 1000)) : null
  const batchCountdown = agentsLive?.intake_window?.remaining_seconds ?? 60

  const NAV_ITEMS: Array<{ id: NavTab; label: string; badge?: string | number }> = [
    { id: 'overview', label: 'Overview' },
    { id: 'factory', label: 'Production Factory 3D' },
    { id: 'twin', label: 'Digital Twin' },
    { id: 'health', label: 'Machine Health' },
    { id: 'schedule', label: 'Production Schedule' },
    { id: 'agents', label: 'Agents & Comparison' },
    { id: 'orders', label: 'Orders / Batch History' },
    { id: 'inventory', label: 'Inventory' },
    { id: 'alarms', label: 'Alarms & Alerts', badge: unacknowledgedCount > 0 ? unacknowledgedCount : undefined },
    { id: 'scenarios', label: 'What-If Scenarios' },
    { id: 'cad_manager', label: 'CAD Assembly Manager' },
    { id: 'path_graph', label: 'Path / Route Graph' },
    { id: 'diagnostics', label: 'Diagnostics & Recovery' },
  ]

  return (
    <div className="min-h-screen bg-[#050507] text-[#f5f5f7] flex flex-col">
      <LoginModal
        isOpen={isLoginModalOpen}
        onClose={() => setIsLoginModalOpen(false)}
        currentUser={currentUser}
        currentRole={currentRole}
        onLoginSuccess={(user, role) => {
          setCurrentUser(user)
          setCurrentRole(role)
          fetchState()
        }}
      />

      {/* Top Operations Status Bar */}
      <header className="sticky top-0 z-40 bg-[#050507]/90 backdrop-blur-xl border-b border-white/10 px-4 lg:px-6 py-3 flex flex-wrap justify-between items-center gap-3">
        <div className="flex items-center gap-3">
          <button
            onClick={() => setMobileMenuOpen((v) => !v)}
            className="lg:hidden px-2.5 py-1.5 rounded-lg border border-white/10 text-xs text-zinc-300"
            aria-label="Toggle navigation"
          >
            ☰
          </button>
          <div className="flex items-center gap-2.5">
            <span className="w-2.5 h-2.5 rounded-full bg-orange-500 shadow-[0_0_12px_rgba(249,115,22,0.8)]" />
            <span className="font-display text-sm sm:text-base font-bold tracking-[0.12em] uppercase text-white">
              AUTOPACK OPS
            </span>
          </div>
          <span className="hidden xl:inline-block text-[11px] font-mono px-2.5 py-0.5 rounded-full bg-white/[0.04] border border-white/10 text-zinc-400">
            3 Lines · 19 Asset Groups · 6 Boxes
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
          {/* System Lifecycle + Admin-only Start/Pause/Stop */}
          <div className="flex items-center gap-1.5 bg-[#0b0b0f] border border-white/10 rounded-full px-2.5 py-1">
            <span
              className={`w-2 h-2 rounded-full ${
                systemState === 'RUNNING'
                  ? 'bg-emerald-400 animate-pulse'
                  : systemState === 'STARTING' || systemState === 'PAUSED'
                  ? 'bg-orange-400 animate-pulse'
                  : systemState === 'ERROR'
                  ? 'bg-red-500'
                  : 'bg-zinc-500'
              }`}
            />
            <span className="font-bold text-white mr-1">{systemState}</span>

            {isAdmin ? (
              <>
                {(systemState === 'STOPPED' || systemState === 'ERROR') && (
                  <button
                    onClick={startSystem}
                    disabled={systemStarting}
                    className="px-3 py-0.5 rounded-full bg-orange-500 hover:bg-orange-400 text-black font-bold transition disabled:opacity-50"
                  >
                    {systemStarting ? 'Starting…' : 'START SYSTEM'}
                  </button>
                )}
                {systemState === 'RUNNING' && (
                  <>
                    <button
                      onClick={pauseSystem}
                      className="px-2.5 py-0.5 rounded-full bg-white/10 hover:bg-orange-500/20 text-orange-300 font-semibold transition"
                    >
                      PAUSE
                    </button>
                    <button
                      onClick={stopSystem}
                      disabled={systemStopping}
                      className="px-2.5 py-0.5 rounded-full bg-red-500/20 hover:bg-red-500/35 text-red-300 font-semibold transition disabled:opacity-50"
                    >
                      {systemStopping ? 'Stopping…' : 'STOP'}
                    </button>
                  </>
                )}
                {systemState === 'PAUSED' && (
                  <>
                    <button
                      onClick={resumeSystem}
                      className="px-2.5 py-0.5 rounded-full bg-emerald-500/20 hover:bg-emerald-500/35 text-emerald-300 font-semibold transition"
                    >
                      RESUME
                    </button>
                    <button
                      onClick={stopSystem}
                      disabled={systemStopping}
                      className="px-2.5 py-0.5 rounded-full bg-red-500/20 hover:bg-red-500/35 text-red-300 font-semibold transition disabled:opacity-50"
                    >
                      STOP
                    </button>
                  </>
                )}
              </>
            ) : (
              <span className="text-zinc-500 px-1.5">
                {currentRole === 'evaluator' ? 'READ-ONLY' : 'ADMIN CONTROL'}
              </span>
            )}
          </div>

          {/* 60s Batch Countdown */}
          <div className="hidden sm:flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-[#0b0b0f] border border-white/10 text-zinc-300">
            <span className="text-zinc-500">BATCH</span>
            <span className="text-orange-400 font-bold">{batchCountdown}s</span>
          </div>

          {/* API + WS + Telemetry Freshness */}
          <div className="hidden md:flex items-center gap-2 px-2.5 py-1 rounded-full bg-[#0b0b0f] border border-white/10">
            <span className={apiConnected ? 'text-emerald-400' : 'text-red-400'}>
              API:{apiConnected ? 'OK' : 'DOWN'}
            </span>
            <span className="text-zinc-600">·</span>
            <span
              className={
                wsStatus === 'CONNECTED'
                  ? 'text-emerald-400'
                  : wsStatus === 'STALE'
                  ? 'text-purple-300'
                  : 'text-orange-300'
              }
            >
              WS:{wsStatus}
            </span>
            {telemetryAgeS !== null && (
              <>
                <span className="text-zinc-600">·</span>
                <span className="text-zinc-400">{telemetryAgeS}s ago</span>
              </>
            )}
          </div>

          {/* Alarm Badge */}
          {unacknowledgedCount > 0 && (
            <button
              onClick={() => setActiveTab('alarms')}
              className="px-2.5 py-1 rounded-full bg-red-500/15 border border-red-500/40 text-red-300 font-bold animate-pulse"
            >
              {unacknowledgedCount} ALARM{unacknowledgedCount > 1 ? 'S' : ''}
            </button>
          )}

          {/* Audio State */}
          <button
            onClick={() => {
              unlockAudioContext()
              if (!audioEnabled) {
                audioEnabledRef.current = true
                audioMutedRef.current = false
                setAudioEnabled(true)
                setAudioMuted(false)
              } else {
                setAudioMuted((m) => {
                  const next = !m
                  audioMutedRef.current = next
                  if (next) stopCriticalContinuousBeep()
                  return next
                })
              }
            }}
            title="CRITICAL alarms only (one 5s beep)"
            className={`px-2.5 py-1 rounded-full border transition ${
              audioEnabled && !audioMuted
                ? 'bg-orange-500/15 border-orange-500/40 text-orange-300'
                : 'bg-[#0b0b0f] border-white/10 text-zinc-400 hover:text-white'
            }`}
          >
            {audioEnabled ? (audioMuted ? 'AUDIO MUTED' : 'CRIT AUDIO ON') : 'ENABLE AUDIO'}
          </button>

          {/* Role & Account */}
          <button
            onClick={() => setIsLoginModalOpen(true)}
            className="flex items-center gap-2 px-3 py-1 rounded-full bg-[#0b0b0f] hover:bg-white/[0.06] border border-white/15 text-zinc-200 transition"
          >
            <span className="uppercase font-bold text-orange-400">{currentRole || 'GUEST'}</span>
            {currentUser && (
              <span className="hidden xl:inline max-w-[110px] truncate text-zinc-400">
                {currentUser.email}
              </span>
            )}
          </button>
        </div>
      </header>

      {/* API / Auth Error Banner */}
      {apiError && (
        <div className="bg-red-950/60 border-b border-red-500/40 px-6 py-2.5 text-xs font-mono text-red-200 flex justify-between items-center">
          <span>Connection / Authorization Notice: {apiError}</span>
          <button onClick={() => setApiError(null)} className="text-red-300 hover:text-white">
            Dismiss
          </button>
        </div>
      )}

      {/* Main Shell */}
      <div className="flex-1 flex min-h-0 relative">
        {/* Sidebar */}
        <aside
          className={`${
            mobileMenuOpen ? 'fixed inset-y-16 left-0 z-30 flex' : 'hidden lg:flex'
          } w-56 xl:w-60 shrink-0 bg-[#07070a] border-r border-white/10 p-3 flex-col gap-1 overflow-y-auto`}
        >
          {NAV_ITEMS.map((item) => {
            const active = activeTab === item.id
            return (
              <button
                key={item.id}
                onClick={() => {
                  setActiveTab(item.id)
                  setMobileMenuOpen(false)
                }}
                className={`w-full text-left px-3.5 py-2.5 rounded-xl text-xs font-medium flex items-center justify-between transition ${
                  active
                    ? 'bg-orange-500/15 text-orange-300 border border-orange-500/30 font-semibold'
                    : 'text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-100 border border-transparent'
                }`}
              >
                <span className="truncate">{item.label}</span>
                {item.badge !== undefined && (
                  <span className="px-1.5 py-0.5 rounded-full bg-red-500/20 text-red-300 font-mono text-[10px] font-bold">
                    {item.badge}
                  </span>
                )}
              </button>
            )
          })}

          <div className="mt-auto pt-4">
            <div className="p-3.5 bg-[#0b0b0f] rounded-2xl border border-white/10 text-[11px] font-mono text-zinc-400 space-y-1.5">
              <div className="flex justify-between">
                <span>Lines</span>
                <span className="text-white font-semibold">3</span>
              </div>
              <div className="flex justify-between">
                <span>Asset Groups</span>
                <span className="text-white font-semibold">19</span>
              </div>
              <div className="flex justify-between">
                <span>Hopper Stock</span>
                <span className="text-orange-400 font-semibold">
                  {totalHopperBalls !== null ? totalHopperBalls.toLocaleString() : '—'}
                </span>
              </div>
              <div className="flex justify-between">
                <span>Conservation</span>
                <span className={invSummary?.conservation_verified === false ? 'text-red-400' : 'text-emerald-400'}>
                  {invSummary ? (invSummary.conservation_verified ? '3,528 OK' : 'CHECK') : '—'}
                </span>
              </div>
            </div>
          </div>
        </aside>

        {/* Main Content Canvas */}
        <main className="flex-1 overflow-y-auto p-4 sm:p-6 lg:p-8 min-w-0">
          {!isAuthorizedOps ? (
            <div className="max-w-lg mx-auto mt-16 bg-[#0b0b0f] border border-white/10 rounded-3xl p-8 text-center space-y-4">
              <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">
                Operations Authentication
              </span>
              <h2 className="text-2xl font-bold text-white">Sign in to inspect factory operations</h2>
              <p className="text-xs text-zinc-400">
                Authorized credentials (Admin, Operator, Evaluator, or Viewer) are required to stream live telemetry and view the 3D factory.
              </p>
              <button
                onClick={() => setIsLoginModalOpen(true)}
                className="px-6 py-2.5 rounded-full bg-orange-500 hover:bg-orange-400 text-black font-semibold text-xs transition"
              >
                Open Sign In
              </button>
            </div>
          ) : (
            <>
              {/* 1. OVERVIEW */}
              {activeTab === 'overview' && (
                <div className="space-y-6">
                  <div className="flex flex-wrap justify-between items-end gap-4">
                    <div>
                      <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">
                        Unified Operations View
                      </span>
                      <h1 className="text-2xl sm:text-3xl font-bold text-white mt-0.5">
                        AutoPack Digital Twin Factory
                      </h1>
                    </div>
                    <div className="text-xs font-mono text-zinc-400">
                      Clock 1:1 Real-Time · {systemState === 'RUNNING' ? 'Live Production Active' : 'Stationary'}
                    </div>
                  </div>

                  {/* Pre-Start Readiness Checklist */}
                  {systemState !== 'RUNNING' && (
                    <div className="bg-[#0b0b0f] border border-orange-500/30 rounded-2xl p-5 space-y-4">
                      <div className="flex flex-wrap justify-between items-center gap-3">
                        <div>
                          <h2 className="text-sm font-bold text-white">
                            System {systemState} — Pre-Start Readiness Verification
                          </h2>
                          <p className="text-xs text-zinc-400 mt-0.5">
                            {isAdmin
                              ? 'All subsystems verified below activate together upon pressing START SYSTEM.'
                              : 'Awaiting administrator START SYSTEM. Factory geometry remains stationary.'}
                          </p>
                        </div>
                        {isAdmin && (systemState === 'STOPPED' || systemState === 'ERROR') && (
                          <button
                            onClick={startSystem}
                            disabled={systemStarting}
                            className="px-5 py-2 rounded-full bg-orange-500 hover:bg-orange-400 text-black font-bold text-xs transition"
                          >
                            {systemStarting ? 'Starting…' : 'START SYSTEM'}
                          </button>
                        )}
                      </div>
                      {readiness?.readiness_checks && (
                        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-2.5 text-[11px] font-mono">
                          {readiness.readiness_checks.map((chk: any) => (
                            <div
                              key={chk.name}
                              className="bg-[#050507] border border-white/10 rounded-xl px-3 py-2 flex items-center justify-between gap-2"
                            >
                              <span className="text-zinc-300 truncate">{chk.name}</span>
                              <span
                                className={
                                  chk.passed === true
                                    ? 'text-emerald-400 font-bold'
                                    : chk.passed === false
                                    ? 'text-red-400 font-bold'
                                    : 'text-zinc-500'
                                }
                              >
                                {chk.passed === true ? 'PASS' : chk.passed === false ? 'FAIL' : 'PENDING'}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}

                  {/* Balanced KPI Row */}
                  <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
                    <div className="bg-[#0b0b0f] border border-white/10 p-4 rounded-2xl">
                      <div className="text-[10px] font-mono text-zinc-500 uppercase">Inventory Conservation</div>
                      <div className="text-2xl font-bold font-mono text-white mt-1">
                        {totalHopperBalls !== null ? `${totalHopperBalls.toLocaleString()} in Hoppers` : '—'}
                      </div>
                      <div className="text-[11px] font-mono text-emerald-400 mt-1">
                        {invSummary?.conservation_verified ? '3,528 Total Conserved' : 'Verifying…'}
                      </div>
                    </div>
                    <div className="bg-[#0b0b0f] border border-white/10 p-4 rounded-2xl">
                      <div className="text-[10px] font-mono text-zinc-500 uppercase">Worst Local Asset Health</div>
                      <div className="text-2xl font-bold font-mono text-orange-400 mt-1">
                        {telemetrySnap?.fleet_health?.min_health != null
                          ? `${Number(telemetrySnap.fleet_health.min_health).toFixed(1)}%`
                          : '100.0%'}
                      </div>
                      <div className="text-[11px] font-mono text-zinc-400 mt-1 truncate">
                        {telemetrySnap?.fleet_health?.worst_asset_id || 'All 19 Assets Nominal'}
                      </div>
                    </div>
                    <div className="bg-[#0b0b0f] border border-white/10 p-4 rounded-2xl">
                      <div className="text-[10px] font-mono text-zinc-500 uppercase">60s Batch &amp; Arbiter</div>
                      <div className="text-2xl font-bold font-mono text-white mt-1">
                        {agentsLive?.coordinator_state || 'STOPPED'}
                      </div>
                      <div className="text-[11px] font-mono text-zinc-400 mt-1">
                        Window: {batchCountdown}s · Queue: {agentsLive?.fifo_queue_depth ?? 0}
                      </div>
                    </div>
                    <div className="bg-[#0b0b0f] border border-white/10 p-4 rounded-2xl">
                      <div className="text-[10px] font-mono text-zinc-500 uppercase">Orders &amp; Boxes</div>
                      <div className="text-2xl font-bold font-mono text-white mt-1">{orders.length} Orders</div>
                      <div className="text-[11px] font-mono text-zinc-400 mt-1">
                        Active Boxes: {twinState?.observed_box_count ?? 0} / 6
                      </div>
                    </div>
                  </div>

                  {/* Embedded All-3-Lines Live Digital Twin Overview */}
                  <DigitalTwin3DView
                    twinData={twinState}
                    hoppers={hoppers}
                    systemRunning={systemState === 'RUNNING'}
                    wsStatus={wsStatus}
                    userRole={currentRole}
                    heightClass="h-[420px] xl:h-[480px]"
                  />

                  {/* 3 Production Lines Summary */}
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    {[1, 2, 3].map((line) => {
                      const lineData = twinState?.lines?.[String(line)]
                      const lineConv = telemetrySnap?.assets?.[`L${line}_PRODUCT_CONVEYOR`]
                      return (
                        <div key={line} className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 space-y-3">
                          <div className="flex justify-between items-center">
                            <h3 className="font-bold text-base text-white">Line {line}</h3>
                            <span
                              className={`text-[10px] font-mono px-2.5 py-0.5 rounded-full border ${
                                lineData?.condition === 'HEALTHY' || !lineData
                                  ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
                                  : lineData?.condition === 'TRIPPED' || lineData?.condition === 'PROTECTED_STOP' || lineData?.status === 'FAULTED'
                                  ? 'bg-red-500/15 border-red-500/40 text-red-300'
                                  : lineData?.condition === 'SENSOR_LOST' || lineData?.condition === 'STALE' || lineData?.condition === 'UNCERTAIN'
                                  ? 'bg-purple-500/15 border-purple-500/40 text-purple-300'
                                  : 'bg-amber-500/15 border-amber-500/40 text-amber-300'
                              }`}
                            >
                              {lineData?.status || 'READY'}
                            </span>
                          </div>
                          <div className="space-y-1 text-xs font-mono text-zinc-400">
                            <div className="flex justify-between">
                              <span>Drive Temp:</span>
                              <span className="text-white">
                                {lineConv?.signals?.temperature_c?.value != null
                                  ? `${Number(lineConv.signals.temperature_c.value).toFixed(1)} °C`
                                  : lineData?.temperature_c != null
                                  ? `${Number(lineData.temperature_c).toFixed(1)} °C`
                                  : '—'}
                              </span>
                            </div>
                            <div className="flex justify-between">
                              <span>Utilization:</span>
                              <span className="text-white">
                                {lineData?.utilization != null ? `${(lineData.utilization * 100).toFixed(0)}%` : '0%'}
                              </span>
                            </div>
                          </div>
                          <div className="grid grid-cols-4 gap-1.5 pt-2 border-t border-white/10">
                            {['P1', 'P2', 'P3', 'P4'].map((p) => {
                              const h = hoppers.find((hp) => hp.line === line && hp.product === p)
                              return (
                                <div key={p} className="p-1.5 bg-[#050507] rounded-lg text-center border border-white/5">
                                  <span className="w-1.5 h-1.5 rounded-full inline-block mr-1" style={{ backgroundColor: PRODUCT_COLORS[p] }} />
                                  <span className="text-[11px] font-mono font-bold text-zinc-200">{p}</span>
                                  <div className="text-[11px] font-mono text-zinc-400">{h?.available_balls ?? '—'}</div>
                                </div>
                              )
                            })}
                          </div>
                        </div>
                      )
                    })}
                  </div>
                </div>
              )}

              {/* 2. PRODUCTION FACTORY 3D */}
              {activeTab === 'factory' && (
                <div className="space-y-4">
                  <div>
                    <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Ground-Truth Authoritative Process</span>
                    <h1 className="text-2xl font-bold text-white mt-0.5">Production Factory 3D Model</h1>
                    <p className="text-xs text-zinc-400">
                      168 SolidWorks STEP AP214 meshes · 6 reusable 80-ball boxes · 3.0 mm glass marble visualization driven by backend state.
                    </p>
                  </div>
                  <Factory3DView systemRunning={systemState === 'RUNNING'} heightClass="h-[520px] xl:h-[620px]" />
                </div>
              )}

              {/* 3. DIGITAL TWIN */}
              {activeTab === 'twin' && (
                <div className="space-y-4">
                  <div className="flex flex-wrap justify-between items-center gap-3">
                    <div>
                      <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Observation-Only Mirror</span>
                      <h1 className="text-2xl font-bold text-white mt-0.5">Observed Digital Twin</h1>
                      <p className="text-xs text-zinc-400">
                        Same factory CAD geometry driven strictly by virtual telemetry observations (SIMULATED).
                      </p>
                    </div>
                    <div className="text-xs font-mono bg-[#0b0b0f] border border-white/10 text-zinc-300 px-3 py-1.5 rounded-xl">
                      WS Stream: <span className="text-orange-400">{wsStatus}</span>
                    </div>
                  </div>
                  <DigitalTwin3DView
                    twinData={twinState}
                    hoppers={hoppers}
                    systemRunning={systemState === 'RUNNING'}
                    wsStatus={wsStatus}
                    userRole={currentRole}
                    heightClass="h-[520px] xl:h-[580px]"
                  />
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    {[1, 2, 3].map((line) => {
                      const lineData = twinState?.lines?.[String(line)]
                      const snap = telemetrySnap?.lines?.[`line_${line}`]
                      return (
                        <div key={line} className="bg-[#0b0b0f] border border-white/10 p-4 rounded-2xl space-y-2.5 text-xs font-mono">
                          <div className="flex justify-between items-center">
                            <span className="font-bold text-white">Line {line} Observed Stream</span>
                            <span className="text-[10px] px-2 py-0.5 rounded-full bg-orange-500/10 text-orange-300 border border-orange-500/25">
                              {telemetrySnap?.label || 'SIMULATED'}
                            </span>
                          </div>
                          <div className="flex justify-between text-zinc-400">
                            <span>Motor Temp:</span>
                            <span className="text-orange-300">
                              {snap?.motor_temperature?.value != null
                                ? `${Number(snap.motor_temperature.value).toFixed(1)} °C`
                                : lineData?.temperature_c != null
                                ? `${Number(lineData.temperature_c).toFixed(1)} °C`
                                : '—'}
                            </span>
                          </div>
                          <div className="flex justify-between text-zinc-400">
                            <span>Conveyor Speed:</span>
                            <span className="text-white">
                              {snap?.conveyor_speed?.value != null ? `${Number(snap.conveyor_speed.value).toFixed(1)} mm/s` : '—'}
                            </span>
                          </div>
                          <div className="flex justify-between text-zinc-400">
                            <span>Dispenser State:</span>
                            <span className="text-emerald-300">{snap?.dispenser_state?.value ?? 'IDLE'}</span>
                          </div>
                          <div className="flex justify-between text-zinc-400">
                            <span>Condition:</span>
                            <span className={lineData?.condition === 'HEALTHY' ? 'text-emerald-400' : 'text-orange-400'}>
                              {lineData?.condition ?? 'HEALTHY'}
                            </span>
                          </div>
                        </div>
                      )
                    })}
                  </div>
                </div>
              )}

              {/* 4. MACHINE HEALTH */}
              {activeTab === 'health' && (
                <MachineHealth
                  twinData={twinState}
                  telemetrySnap={telemetrySnap}
                  wsStatus={wsStatus}
                  userRole={currentRole}
                  onRefreshState={fetchState}
                />
              )}

              {/* 5. PRODUCTION SCHEDULE */}
              {activeTab === 'schedule' && (
                <div className="space-y-6">
                  <div>
                    <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Live Dispatch &amp; 60s Batching</span>
                    <h1 className="text-2xl font-bold text-white mt-0.5">Production Schedule</h1>
                    <p className="text-xs text-zinc-400 mt-1">
                      Current 60-second order intake window, FIFO arbitration queue, and active 6-box routing assignments.
                    </p>
                  </div>

                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs font-mono">
                    <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 space-y-1">
                      <div className="text-[10px] text-zinc-500 uppercase">Current Intake Window</div>
                      <div className="text-xl font-bold text-orange-400">{batchCountdown}s remaining</div>
                      <div className="text-zinc-400">
                        Batch: {agentsLive?.intake_window?.active_batch_id || 'Awaiting RUNNING intake'}
                      </div>
                    </div>
                    <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 space-y-1">
                      <div className="text-[10px] text-zinc-500 uppercase">FIFO Planning Queue</div>
                      <div className="text-xl font-bold text-white">{agentsLive?.fifo_queue_depth ?? 0} queued</div>
                      <div className="text-zinc-400 truncate">
                        {(agentsLive?.queued_batches || []).join(', ') || 'No frozen batches waiting'}
                      </div>
                    </div>
                    <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 space-y-1">
                      <div className="text-[10px] text-zinc-500 uppercase">Active Fleet Dispatch</div>
                      <div className="text-xl font-bold text-emerald-400">
                        {(simState?.boxes || []).filter((b: any) => b.state !== 'STORAGE').length} / 6 Boxes In Transit
                      </div>
                      <div className="text-zinc-400">
                        Pending Orchestrator Batches: {simState?.pending_batches_count ?? 0}
                      </div>
                    </div>
                  </div>

                  {/* 6-Box Fleet Live Schedule Table */}
                  <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl overflow-x-auto">
                    <div className="px-5 py-3.5 border-b border-white/10 text-sm font-bold text-white">
                      6-Box Reusable Fleet Dispatch &amp; Route Position
                    </div>
                    <table className="w-full text-left text-xs font-mono">
                      <thead className="bg-[#050507] text-zinc-400 uppercase text-[10px] border-b border-white/10">
                        <tr>
                          <th className="p-3">Box ID</th>
                          <th className="p-3">State</th>
                          <th className="p-3">Assigned Order</th>
                          <th className="p-3">Node</th>
                          <th className="p-3">Fill (Max 80)</th>
                          <th className="p-3">Coordinates (mm)</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/5">
                        {(simState?.boxes || []).length === 0 ? (
                          <tr>
                            <td colSpan={6} className="p-6 text-center text-zinc-500">No box telemetry yet.</td>
                          </tr>
                        ) : (
                          (simState?.boxes || []).map((bx: any) => (
                            <tr key={bx.id} className="hover:bg-white/[0.02]">
                              <td className="p-3 text-orange-400 font-bold">{bx.id}</td>
                              <td className="p-3">
                                <span
                                  className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
                                    bx.state === 'STORAGE'
                                      ? 'bg-zinc-800 text-zinc-400'
                                      : bx.state === 'FILLING'
                                      ? 'bg-orange-500/15 text-orange-300'
                                      : 'bg-emerald-500/15 text-emerald-300'
                                  }`}
                                >
                                  {bx.state}
                                </span>
                              </td>
                              <td className="p-3 text-zinc-200">{bx.order_id || '—'}</td>
                              <td className="p-3 text-zinc-300">{bx.current_node}</td>
                              <td className="p-3 text-white">{bx.fill_count} / {bx.capacity}</td>
                              <td className="p-3 text-zinc-400">
                                ({Number(bx.x_mm).toFixed(1)}, {Number(bx.y_mm).toFixed(1)}, {Number(bx.z_mm).toFixed(1)})
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* 6. AGENTS & PLAN COMPARISON */}
              {activeTab === 'agents' && (
                <AgentsDashboard userRole={currentRole || 'viewer'} systemState={systemState} />
              )}

              {/* 7. ORDERS & BATCH HISTORY */}
              {activeTab === 'orders' && (
                <div className="space-y-6">
                  <div className="flex flex-wrap justify-between items-center gap-3">
                    <div>
                      <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Order Fulfillment Ledger</span>
                      <h1 className="text-2xl font-bold text-white mt-0.5">Orders &amp; Archived History</h1>
                    </div>
                    <div className="flex gap-1.5 text-xs font-mono">
                      {(['all', 'active', 'completed'] as const).map((f) => (
                        <button
                          key={f}
                          onClick={() => setOrderViewFilter(f)}
                          className={`px-3 py-1 rounded-full border uppercase transition ${
                            orderViewFilter === f
                              ? 'bg-orange-500 text-black border-orange-500 font-semibold'
                              : 'bg-[#0b0b0f] text-zinc-400 border-white/10 hover:text-white'
                          }`}
                        >
                          {f}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="bg-[#050507] text-zinc-400 uppercase font-mono text-[10px] border-b border-white/10">
                        <tr>
                          <th className="p-3">Order ID</th>
                          <th className="p-3">Priority</th>
                          <th className="p-3">Batch</th>
                          <th className="p-3">Box</th>
                          <th className="p-3">Items</th>
                          <th className="p-3">Total (₹)</th>
                          <th className="p-3">Status</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/5 font-mono">
                        {orders
                          .filter((o) => {
                            if (orderViewFilter === 'active') return !['COMPLETED', 'CANCELLED'].includes(o.state)
                            if (orderViewFilter === 'completed') return o.state === 'COMPLETED'
                            return true
                          })
                          .map((o) => (
                            <tr key={o.order_id} className="hover:bg-white/[0.02]">
                              <td className="p-3 text-orange-400 font-bold">{o.order_id}</td>
                              <td className="p-3 uppercase text-zinc-300">{o.order_type}</td>
                              <td className="p-3 text-zinc-400">{o.batch_id || '—'}</td>
                              <td className="p-3 text-zinc-400">{o.box_id || '—'}</td>
                              <td className="p-3 text-zinc-300">{JSON.stringify(o.items)}</td>
                              <td className="p-3 text-white">₹{(o.total_paise / 100).toFixed(2)}</td>
                              <td className="p-3">
                                <span
                                  className={`px-2 py-0.5 rounded-full text-[10px] font-bold ${
                                    o.state === 'COMPLETED'
                                      ? 'bg-emerald-500/15 text-emerald-300'
                                      : o.state === 'IN_PRODUCTION'
                                      ? 'bg-orange-500/15 text-orange-300'
                                      : o.state === 'CANCELLED'
                                      ? 'bg-red-500/15 text-red-300'
                                      : 'bg-zinc-800 text-zinc-300'
                                  }`}
                                >
                                  {o.state}
                                </span>
                              </td>
                            </tr>
                          ))}
                        {orders.length === 0 && (
                          <tr>
                            <td colSpan={7} className="p-6 text-center text-zinc-500">No orders recorded yet.</td>
                          </tr>
                        )}
                      </tbody>
                    </table>
                  </div>

                  {/* Terminal Sink Archived Deliveries */}
                  <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl overflow-x-auto">
                    <div className="px-5 py-3.5 border-b border-white/10 text-sm font-bold text-white">
                      Delivered &amp; Archived History ({deliveries.length})
                    </div>
                    <table className="w-full text-left text-xs font-mono">
                      <thead className="bg-[#050507] text-zinc-400 uppercase text-[10px] border-b border-white/10">
                        <tr>
                          <th className="p-3">Delivery ID</th>
                          <th className="p-3">Order ID</th>
                          <th className="p-3">Box</th>
                          <th className="p-3">Delivered Qty</th>
                          <th className="p-3">Cycle Time</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-white/5">
                        {deliveries.length === 0 ? (
                          <tr>
                            <td colSpan={5} className="p-5 text-center text-zinc-500">No completed deliveries archived yet.</td>
                          </tr>
                        ) : (
                          deliveries.map((d: any) => (
                            <tr key={d.delivery_id}>
                              <td className="p-3 text-emerald-400">{d.delivery_id}</td>
                              <td className="p-3 text-white">{d.order_id}</td>
                              <td className="p-3 text-zinc-400">{d.box_id}</td>
                              <td className="p-3 text-zinc-200">{d.delivered_qty} spheres</td>
                              <td className="p-3 text-orange-300">{Number(d.elapsed_s).toFixed(2)}s</td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* 8. INVENTORY */}
              {activeTab === 'inventory' && (
                <div className="space-y-6">
                  <div className="flex flex-wrap justify-between items-center gap-3">
                    <div>
                      <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Ball Conservation Ledger</span>
                      <h1 className="text-2xl font-bold text-white mt-0.5">12-Hopper Inventory</h1>
                    </div>
                    <span className="text-xs font-mono bg-emerald-500/10 border border-emerald-500/30 text-emerald-300 px-3.5 py-1.5 rounded-full font-bold">
                      {invSummary?.conservation_verified ? '3,528 Conservation Verified' : 'Tracking…'}
                    </span>
                  </div>

                  {invSummary?.state_counts && (
                    <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3 text-xs font-mono">
                      {Object.entries(invSummary.state_counts).map(([k, v]: [string, any]) => (
                        <div key={k} className="bg-[#0b0b0f] border border-white/10 rounded-xl p-3">
                          <div className="text-[10px] text-zinc-500 uppercase">{k}</div>
                          <div className="text-lg font-bold text-white mt-0.5">{v}</div>
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
                    {[1, 2, 3].map((line) => {
                      const lineHoppers = hoppers.filter((h) => h.line === line)
                      return (
                        <div key={line} className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 space-y-3">
                          <h3 className="font-bold text-base text-white">Line {line} Hoppers</h3>
                          {['P1', 'P2', 'P3', 'P4'].map((prod) => {
                            const h = lineHoppers.find((lh) => lh.product === prod)
                            const avail = h ? h.available_balls : 0
                            const cap = h?.capacity || 294
                            const pct = Math.min(100, (avail / cap) * 100)
                            return (
                              <div key={prod} className="p-3 bg-[#050507] rounded-xl border border-white/5 space-y-2">
                                <div className="flex justify-between items-center text-xs font-mono">
                                  <div className="flex items-center gap-2">
                                    <span className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: PRODUCT_COLORS[prod] }} />
                                    <span className="font-bold text-white">{prod}</span>
                                  </div>
                                  <span className="text-zinc-300 font-bold">
                                    {h ? `${avail} / ${cap}` : '—'}
                                  </span>
                                </div>
                                <div className="w-full bg-white/10 rounded-full h-1.5">
                                  <div
                                    className="h-1.5 rounded-full transition-all"
                                    style={{ width: `${pct}%`, backgroundColor: PRODUCT_COLORS[prod] }}
                                  />
                                </div>
                              </div>
                            )
                          })}
                        </div>
                      )
                    })}
                  </div>
                </div>
              )}

              {/* 9. ALARMS & PROTECTION */}
              {activeTab === 'alarms' && (
                <div className="space-y-6">
                  <div className="flex flex-wrap items-center justify-between gap-4">
                    <div>
                      <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Safety &amp; Notifications</span>
                      <h1 className="text-2xl font-bold text-white mt-0.5">Alarms &amp; Automatic Protection</h1>
                      <p className="text-xs text-zinc-400 mt-1">
                        CRITICAL alarms trigger ONE continuous 5-second beep after gesture enablement. WARNING &amp; ERROR remain visual only.
                      </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2.5 text-xs">
                      <button
                        onClick={() => {
                          unlockAudioContext()
                          audioEnabledRef.current = true
                          setAudioEnabled(true)
                          setAudioMuted((m) => {
                            const next = !m
                            audioMutedRef.current = next
                            if (next) stopCriticalContinuousBeep()
                            return next
                          })
                        }}
                        className={`px-3.5 py-1.5 rounded-full border font-semibold transition ${
                          audioEnabled && !audioMuted
                            ? 'bg-orange-500/15 border-orange-500/40 text-orange-300'
                            : 'bg-[#0b0b0f] border-white/10 text-zinc-400 hover:text-white'
                        }`}
                      >
                        {audioEnabled ? (audioMuted ? 'Audio Muted' : 'Critical Audio ON') : 'Enable Audio'}
                      </button>
                      <button
                        onClick={() => {
                          unlockAudioContext()
                          audioEnabledRef.current = true
                          audioMutedRef.current = false
                          setAudioEnabled(true)
                          setAudioMuted(false)
                          playCriticalContinuousBeep(audioVolume)
                        }}
                        className="px-3.5 py-1.5 rounded-full border border-red-500/40 bg-red-500/10 text-red-300 hover:bg-red-500/20 font-semibold"
                      >
                        Test 5s Critical Beep
                      </button>
                      <label className="flex items-center gap-1.5 font-mono text-zinc-400">
                        Vol
                        <input
                          type="range"
                          min={0.05}
                          max={1}
                          step={0.05}
                          value={audioVolume}
                          onChange={(e) => setAudioVolume(parseFloat(e.target.value))}
                          className="w-20 accent-orange-500"
                        />
                      </label>
                    </div>
                  </div>

                  {/* Protected Assets */}
                  {protectionStatus?.protected_assets?.length > 0 && (
                    <div className="bg-red-950/30 border border-red-500/40 rounded-2xl p-5 space-y-3">
                      <div className="text-sm font-bold text-red-300">
                        Automatic Machine Protection Active ({protectionStatus.protected_assets.length})
                      </div>
                      <div className="space-y-2">
                        {protectionStatus.protected_assets.map((pa: any) => (
                          <div
                            key={pa.asset_id}
                            className="bg-[#050507] border border-red-500/30 rounded-xl p-3.5 flex flex-wrap justify-between items-center gap-3 text-xs font-mono"
                          >
                            <div className="space-y-1">
                              <div className="font-bold text-white">{pa.asset_id} — {pa.fault_state}</div>
                              <div className="text-red-300">{pa.protection_reason}</div>
                              {pa.diagnosis && <div className="text-zinc-300">Diagnosis: {pa.diagnosis}</div>}
                              {pa.recommended_recovery && (
                                <div className="text-orange-300">Proposal: {pa.recommended_recovery}</div>
                              )}
                            </div>
                            {canWriteOps && (
                              <button
                                onClick={() => approveAssetRestart(pa.asset_id)}
                                className="px-4 py-2 rounded-xl bg-orange-500 hover:bg-orange-400 text-black font-bold"
                              >
                                Approve Restart
                              </button>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {/* Severity Filters */}
                  <div className="flex gap-2 text-xs font-mono">
                    {['ALL', 'CRITICAL', 'ERROR', 'WARNING'].map((sev) => (
                      <button
                        key={sev}
                        onClick={() => setAlarmSeverityFilter(sev)}
                        className={`px-3 py-1 rounded-full border transition ${
                          alarmSeverityFilter === sev
                            ? 'bg-orange-500 text-black border-orange-500 font-semibold'
                            : 'bg-[#0b0b0f] text-zinc-400 border-white/10 hover:text-white'
                        }`}
                      >
                        {sev}
                      </button>
                    ))}
                  </div>

                  {alarms.length === 0 ? (
                    <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-10 text-center text-zinc-500 text-xs font-mono">
                      No alarms recorded. All 19 monitored asset groups nominal.
                    </div>
                  ) : (
                    <div className="space-y-2.5">
                      {alarms
                        .filter((a) => alarmSeverityFilter === 'ALL' || a.severity === alarmSeverityFilter)
                        .map((alarm: any) => (
                          <div
                            key={alarm.alarm_id}
                            className={`bg-[#0b0b0f] border rounded-2xl p-4 flex items-start justify-between gap-4 ${
                              alarm.state === 'ACTIVE' && alarm.severity === 'CRITICAL'
                                ? 'border-red-500/60'
                                : alarm.state === 'ACTIVE'
                                ? 'border-orange-500/40'
                                : 'border-white/5 opacity-60'
                            }`}
                          >
                            <div className="flex-1 min-w-0">
                              <div className="flex flex-wrap items-center gap-2 mb-1">
                                <span
                                  className={`text-[10px] font-mono font-bold uppercase px-2 py-0.5 rounded-full ${
                                    alarm.severity === 'CRITICAL'
                                      ? 'bg-red-500/20 text-red-300'
                                      : alarm.severity === 'ERROR'
                                      ? 'bg-orange-500/20 text-orange-300'
                                      : 'bg-amber-500/20 text-amber-300'
                                  }`}
                                >
                                  {alarm.severity}
                                </span>
                                <span className="text-xs font-mono text-white font-semibold">{alarm.alarm_type}</span>
                                <span className="text-xs text-zinc-500 font-mono">{alarm.entity_id}</span>
                                <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-white/5 text-zinc-300">
                                  {alarm.state}
                                </span>
                                {alarm.beep_audio_required && (
                                  <span className="text-[10px] font-mono text-red-300">5s Audio Trigger</span>
                                )}
                              </div>
                              <div className="text-sm text-zinc-200">{alarm.message}</div>
                              <div className="text-[11px] font-mono text-zinc-500 mt-1">
                                Raised: {new Date(alarm.raised_at * 1000).toLocaleString()}
                              </div>
                            </div>
                            {canWriteOps && alarm.state !== 'CLEARED' && (
                              <div className="flex gap-2 shrink-0">
                                {alarm.state === 'ACTIVE' && (
                                  <button
                                    onClick={() => ackAlarm(alarm.alarm_id)}
                                    className="px-3 py-1 text-xs rounded-lg bg-orange-500/15 border border-orange-500/40 text-orange-300 font-semibold"
                                  >
                                    ACK
                                  </button>
                                )}
                                <button
                                  onClick={() => clearAlarm(alarm.alarm_id)}
                                  className="px-3 py-1 text-xs rounded-lg bg-white/5 border border-white/15 text-zinc-300 font-semibold"
                                >
                                  CLEAR
                                </button>
                              </div>
                            )}
                          </div>
                        ))}
                    </div>
                  )}
                </div>
              )}

              {/* 10. WHAT-IF SCENARIOS */}
              {activeTab === 'scenarios' && (
                <div className="space-y-6">
                  <div className="flex flex-wrap justify-between items-center gap-4">
                    <div>
                      <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Predefined Fault &amp; Demand Library</span>
                      <h1 className="text-2xl font-bold text-white mt-0.5">What-If Scenarios</h1>
                      <p className="text-xs text-zinc-400 mt-1">
                        Apply predefined scenarios at a safe production boundary (non-stacking) or run isolated shadow comparisons.
                      </p>
                    </div>
                    {liveScenarioStatus?.has_active && canWriteOps && (
                      <button
                        onClick={restoreLiveScenario}
                        className="px-4 py-2 bg-orange-500 hover:bg-orange-400 text-black text-xs font-bold rounded-xl transition"
                      >
                        End Scenario &amp; Restore Baseline
                      </button>
                    )}
                  </div>

                  {liveScenarioStatus?.active_scenario && (
                    <div className="bg-orange-950/35 border border-orange-500/50 rounded-2xl p-4 flex flex-wrap justify-between items-center gap-4 text-xs">
                      <div>
                        <div className="font-bold text-orange-300 text-sm">
                          ACTIVE SCENARIO: {liveScenarioStatus.active_scenario.name} ({liveScenarioStatus.active_scenario.target_asset_id})
                        </div>
                        <div className="text-zinc-300 font-mono mt-1">
                          {liveScenarioStatus.active_scenario.safe_boundary} · {liveScenarioStatus.active_scenario.expected_sensor_effects}
                        </div>
                      </div>
                      {canWriteOps && (
                        <button onClick={restoreLiveScenario} className="px-3.5 py-1.5 bg-orange-500 text-black font-bold rounded-xl">
                          End &amp; Restore
                        </button>
                      )}
                    </div>
                  )}

                  {liveScenarioMsg && (
                    <div className="bg-[#0b0b0f] border border-orange-500/40 rounded-xl p-3 text-xs font-mono text-orange-200">
                      {liveScenarioMsg}
                    </div>
                  )}

                  <div className="flex flex-wrap gap-2 text-xs">
                    {[
                      { id: 'all', label: 'All Categories' },
                      { id: 'machine', label: 'Machine' },
                      { id: 'conveyor_material', label: 'Conveyor & Material' },
                      { id: 'sensor', label: 'Sensor' },
                      { id: 'inventory', label: 'Inventory' },
                      { id: 'scheduling_demand', label: 'Scheduling & Demand' },
                      { id: 'recovery', label: 'Recovery' },
                    ].map((cat) => (
                      <button
                        key={cat.id}
                        onClick={() => setScenarioCategory(cat.id)}
                        className={`px-3 py-1.5 rounded-full border font-medium transition ${
                          scenarioCategory === cat.id
                            ? 'bg-orange-500 text-black border-orange-500 font-semibold'
                            : 'bg-[#0b0b0f] border-white/10 text-zinc-400 hover:text-white'
                        }`}
                      >
                        {cat.label}
                      </button>
                    ))}
                  </div>

                  <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                    {scenarioCatalog
                      .filter((s) => scenarioCategory === 'all' || s.category === scenarioCategory)
                      .map((s) => {
                        const selectedTarget = scenarioTargets[s.scenario_id] || s.default_target_asset
                        const blockedByActive = liveScenarioStatus?.has_active && s.category !== 'recovery'
                        return (
                          <div key={s.scenario_id} className="bg-[#0b0b0f] border border-white/10 p-4 rounded-2xl flex flex-col justify-between space-y-3">
                            <div className="space-y-1.5">
                              <div className="flex justify-between items-start gap-2">
                                <h4 className="font-bold text-sm text-white">{s.name}</h4>
                                <span
                                  className={`text-[10px] font-mono px-2 py-0.5 rounded-full font-bold ${
                                    s.severity === 'CRITICAL'
                                      ? 'bg-red-500/15 text-red-300 border border-red-500/30'
                                      : s.severity === 'ERROR'
                                      ? 'bg-orange-500/15 text-orange-300 border border-orange-500/30'
                                      : s.severity === 'WARNING'
                                      ? 'bg-amber-500/15 text-amber-300 border border-amber-500/30'
                                      : 'bg-white/5 text-zinc-300 border border-white/10'
                                  }`}
                                >
                                  {s.severity}
                                </span>
                              </div>
                              <div className="text-[10px] font-mono text-zinc-500 uppercase">
                                {s.category} · {s.safe_boundary}
                              </div>
                              <p className="text-xs text-zinc-400">{s.description}</p>
                              <select
                                value={selectedTarget}
                                onChange={(e) => setScenarioTargets((prev) => ({ ...prev, [s.scenario_id]: e.target.value }))}
                                className="bg-[#050507] border border-white/15 rounded-xl px-2.5 py-1.5 text-xs font-mono text-zinc-200 w-full mt-1"
                              >
                                {(s.allowed_targets || [s.default_target_asset]).map((t: string) => (
                                  <option key={t} value={t}>{t}</option>
                                ))}
                              </select>
                            </div>
                            <button
                              onClick={() => applyLiveScenario(s.scenario_id, selectedTarget)}
                              disabled={!canWriteOps || blockedByActive}
                              className="w-full py-2 bg-orange-500 hover:bg-orange-400 disabled:bg-white/5 disabled:text-zinc-500 text-black text-xs font-semibold rounded-xl transition"
                            >
                              {s.category === 'recovery'
                                ? 'Execute Recovery'
                                : blockedByActive
                                ? 'End Active Scenario First'
                                : 'Apply to Live Factory'}
                            </button>
                          </div>
                        )
                      })}
                  </div>

                  {/* Isolated Shadow Benchmark */}
                  <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 space-y-4">
                    <div className="flex flex-wrap justify-between items-center gap-3">
                      <div>
                        <h3 className="font-bold text-base text-white">Isolated Counterfactual Shadow Sandbox</h3>
                        <p className="text-xs text-zinc-400">Runs in an isolated clone without disturbing live Production or Twin.</p>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        {['high_ambient', 'line2_failure', 'rush_surge', 'hopper_depletion'].map((pid) => (
                          <button
                            key={pid}
                            onClick={() => runWhatIfScenario(pid)}
                            disabled={isRunningScenario || !canWriteOps}
                            className="px-3 py-1.5 bg-[#050507] hover:border-orange-500/50 border border-white/15 text-xs font-mono rounded-xl text-zinc-200 disabled:opacity-40"
                          >
                            {pid}
                          </button>
                        ))}
                      </div>
                    </div>
                    {scenarioResult && (
                      <div className="bg-[#050507] border border-white/10 rounded-xl p-4 grid grid-cols-2 sm:grid-cols-4 gap-4 text-xs font-mono">
                        <div>Orders: <span className="font-bold text-white">{scenarioResult.total_orders}</span></div>
                        <div>On-Time: <span className="font-bold text-emerald-400">{scenarioResult.on_time_percentage?.toFixed(1)}%</span></div>
                        <div>Avg Cycle: <span className="font-bold text-white">{scenarioResult.average_cycle_time_s}s</span></div>
                        <div>Thermal Trips: <span className="font-bold text-orange-400">{scenarioResult.thermal_trips}</span></div>
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* 11. CAD ASSEMBLY MANAGER */}
              {activeTab === 'cad_manager' && (
                <div className="space-y-6">
                  <CadAssemblyManager userRole={currentRole} />
                  <CadEditor userRole={currentRole} />
                </div>
              )}

              {/* 12. PATH / ROUTE GRAPH */}
              {activeTab === 'path_graph' && (
                <div className="space-y-4">
                  <div>
                    <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">Conveyor Topology</span>
                    <h1 className="text-2xl font-bold text-white mt-0.5">Path &amp; Route Graph</h1>
                  </div>
                  <PathEditor userRole={currentRole} />
                </div>
              )}

              {/* 13. DIAGNOSTICS & RECOVERY */}
              {activeTab === 'diagnostics' && (
                <div className="space-y-6">
                  <div>
                    <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">System Health &amp; Parameters</span>
                    <h1 className="text-2xl font-bold text-white mt-0.5">Diagnostics, Recovery &amp; Operating Conditions</h1>
                  </div>

                  {/* Protected Asset Recovery Approvals */}
                  <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 space-y-3">
                    <h3 className="font-bold text-white text-sm">Protected Assets &amp; Restart Approval Queue</h3>
                    {protectionStatus?.protected_assets?.length > 0 ? (
                      protectionStatus.protected_assets.map((pa: any) => (
                        <div key={pa.asset_id} className="bg-[#050507] border border-red-500/30 rounded-xl p-3 flex flex-wrap justify-between items-center gap-3 text-xs font-mono">
                          <div>
                            <div className="text-white font-bold">{pa.asset_id} ({pa.fault_state})</div>
                            <div className="text-red-300">{pa.protection_reason}</div>
                            {pa.recommended_recovery && <div className="text-orange-300">{pa.recommended_recovery}</div>}
                          </div>
                          {canWriteOps && (
                            <button
                              onClick={() => approveAssetRestart(pa.asset_id)}
                              className="px-4 py-1.5 rounded-xl bg-orange-500 text-black font-bold"
                            >
                              Approve Restart
                            </button>
                          )}
                        </div>
                      ))
                    ) : (
                      <div className="text-xs font-mono text-emerald-400">No assets in protective stop.</div>
                    )}
                  </div>

                  {/* Operating Conditions */}
                  <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-5 space-y-4">
                    <div className="flex flex-wrap justify-between items-center gap-3">
                      <div>
                        <h3 className="font-bold text-white text-sm">Operating Conditions Register</h3>
                        <p className="text-xs text-zinc-400">Applied directly to simulation model. Locked while RUNNING.</p>
                      </div>
                      {canWriteOps && (
                        <button
                          onClick={saveOperatingConditions}
                          disabled={systemState === 'RUNNING'}
                          className="px-4 py-2 rounded-xl bg-orange-500 hover:bg-orange-400 disabled:opacity-40 text-black font-bold text-xs transition"
                        >
                          Save &amp; Apply
                        </button>
                      )}
                    </div>
                    {conditionsStatus && (
                      <div className="text-xs font-mono text-orange-300 bg-[#050507] border border-orange-500/30 rounded-xl p-3">
                        {conditionsStatus}
                      </div>
                    )}
                    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4 text-xs">
                      {[
                        { label: 'Ambient Temperature (°C)', val: ambientTemp, set: setAmbientTemp },
                        { label: 'Dispense Rate (balls/s)', val: dispenseRate, set: setDispenseRate },
                        { label: 'Conveyor Speed (mm/s)', val: conveyorSpeed, set: setConveyorSpeed },
                        { label: 'Motor Thermal Tau (s)', val: motorTau, set: setMotorTau },
                        { label: 'Motor Max Rise ΔT (°C)', val: motorDeltaTMax, set: setMotorDeltaTMax },
                      ].map((field) => (
                        <div key={field.label} className="bg-[#050507] border border-white/10 rounded-xl p-3.5 space-y-1.5">
                          <label className="text-zinc-400 font-mono block">{field.label}</label>
                          <input
                            type="number"
                            value={field.val}
                            disabled={systemState === 'RUNNING' || !canWriteOps}
                            onChange={(e) => field.set(parseFloat(e.target.value))}
                            className="w-full bg-[#0b0b0f] border border-white/15 rounded-lg p-2 font-mono text-white disabled:opacity-50"
                          />
                        </div>
                      ))}
                    </div>
                  </div>

                  {/* Subsystem & Twin Command Audit */}
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 text-xs font-mono">
                    <div className="bg-[#0b0b0f] border border-white/10 p-5 rounded-2xl space-y-2">
                      <div className="text-zinc-400 font-bold text-sm mb-2">Subsystem Diagnostics</div>
                      <div>Primary Local Store: <span className="text-emerald-400">SQLite WAL (19 Assets, 6 Boxes)</span></div>
                      <div>Firebase Projection: <span className="text-orange-300">Outbox Pattern (Emulator / ADC)</span></div>
                      <div>STEP Geometry: <span className="text-white">168 Real Occurrences</span></div>
                      <div>
                        RL Model Version:{' '}
                        <span className="text-emerald-400">
                          {rlTrainStatus?.active_version || rlTrainStatus?.checkpoint || 'ppo-batch-v1.0.0'}
                        </span>
                      </div>
                    </div>

                    <div className="bg-[#0b0b0f] border border-white/10 p-5 rounded-2xl space-y-2">
                      <div className="text-zinc-400 font-bold text-sm mb-2">Audited Twin Commands ({twinCommands.length})</div>
                      <div className="space-y-1.5 max-h-36 overflow-y-auto">
                        {twinCommands.length === 0 ? (
                          <div className="text-zinc-500">No Twin commands issued in current session.</div>
                        ) : (
                          twinCommands.map((c: any) => (
                            <div key={c.command_id} className="flex justify-between bg-[#050507] px-2.5 py-1.5 rounded border border-white/5">
                              <span className="text-white">{c.command_type} ({c.target || 'system'})</span>
                              <span className="text-orange-300">{c.role} · {c.status}</span>
                            </div>
                          ))
                        )}
                      </div>
                    </div>
                  </div>
                </div>
              )}
            </>
          )}
        </main>
      </div>
    </div>
  )
}
