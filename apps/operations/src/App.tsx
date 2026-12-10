import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { User, onAuthStateChanged } from 'firebase/auth'
import { auth } from './firebase'
import { apiFetch, connectTwinWebSocket, WsConnectionStatus } from './api/client'
import LoginModal from './components/auth/LoginModal'
import DigitalTwin3DView from './components/twin/DigitalTwin3DView'
import AgentsDashboard from './components/agents/AgentsDashboard'
import LiveExecutionPlanPanel from './components/plan/LiveExecutionPlanPanel'
import HeaderAlertsDropdown from './components/alerts/HeaderAlertsDropdown'
import TelemetryDrawer from './components/telemetry/TelemetryDrawer'
import {
  playBallDispenseCue,
  playBoxDepartCue,
  playCriticalContinuousBeep,
  stopCriticalContinuousBeep,
  stopSimAudio,
  unlockAudioContext,
  updateConveyorHum,
} from './utils/soundEngine'
import {
  buildLiveExecutionSnapshot,
  createExecutionTrackerState,
  ExecutionFeedEvent,
  ExecutionOrderView,
} from './utils/executionPlan'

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

type NavTab = 'home' | 'orders' | 'scenarios' | 'agents'

function computeEffectiveBeltSpeed(twinState: any, simState: any, systemRunning: boolean): number {
  if (!systemRunning) return 0
  let maxSpeed = 0

  if (twinState?.lines) {
    for (const ln of ['1', '2', '3']) {
      const spd = Number(twinState.lines[ln]?.conveyor_speed_mm_s ?? 0)
      if (Number.isFinite(spd) && spd > maxSpeed) maxSpeed = spd
    }
  }

  const obsBoxes: any[] = twinState?.observed_boxes || simState?.boxes || []
  const anyBoxMoving = obsBoxes.some(
    (b: any) =>
      b.state &&
      b.state !== 'STORAGE' &&
      b.state !== 'FILLING' &&
      b.state !== 'IDLE',
  )
  if (anyBoxMoving && maxSpeed < 35) {
    maxSpeed = 55
  }

  const activeBallsCount =
    twinState?.observed_active_balls?.length ?? simState?.active_balls_count ?? 0
  if (activeBallsCount > 0 && maxSpeed < 25) {
    maxSpeed = 45
  }

  return maxSpeed
}

export default function App() {
  const [currentUser, setCurrentUser] = useState<User | null>(null)
  const [currentRole, setCurrentRole] = useState<string | null>(null)
  const [isLoginModalOpen, setIsLoginModalOpen] = useState<boolean>(false)
  const [mobileMenuOpen, setMobileMenuOpen] = useState<boolean>(false)
  const [isTelemetryDrawerOpen, setIsTelemetryDrawerOpen] = useState<boolean>(false)

  const [wsStatus, setWsStatus] = useState<WsConnectionStatus>('DISCONNECTED')
  const [lastFrameAtMs, setLastFrameAtMs] = useState<number>(0)
  const [apiConnected, setApiConnected] = useState<boolean>(true)
  const [apiError, setApiError] = useState<string | null>(null)

  // System lifecycle & readiness
  const [systemState, setSystemState] = useState<string>('STOPPED')
  const [readiness, setReadiness] = useState<any>(null)
  const [systemStarting, setSystemStarting] = useState(false)
  const [systemStopping, setSystemStopping] = useState(false)

  // Alarm & Critical Audio (independent from Sim Audio)
  const [alarms, setAlarms] = useState<any[]>([])
  const [protectionStatus, setProtectionStatus] = useState<any>({ protected_assets: [], audit_history: [] })
  const [unacknowledgedCount, setUnacknowledgedCount] = useState(0)
  const [audioEnabled, setAudioEnabled] = useState(false)
  const [audioMuted, setAudioMuted] = useState(false)
  const [audioVolume, setAudioVolume] = useState(0.35)
  const audioEnabledRef = useRef(false)
  const audioMutedRef = useRef(false)
  const audioVolumeRef = useRef(0.35)
  const seenCriticalAlarmIds = useRef<Set<string>>(new Set())
  const audioSeededRef = useRef(false)

  // Mechanical Simulation Audio (independent from Critical Alarm Audio)
  const [simAudioMuted, setSimAudioMuted] = useState(false)
  const simAudioMutedRef = useRef(false)
  const prevBallIdsRef = useRef<Set<string> | null>(null)
  const prevBoxStatesRef = useRef<Map<string, string>>(new Map())
  const boxSoundSeededRef = useRef(false)

  // Live Execution Plan
  const executionTrackerRef = useRef(createExecutionTrackerState())
  const [activeExecutionOrders, setActiveExecutionOrders] = useState<ExecutionOrderView[]>([])
  const [executionFeed, setExecutionFeed] = useState<ExecutionFeedEvent[]>([])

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

  useEffect(() => {
    simAudioMutedRef.current = simAudioMuted
    if (simAudioMuted) stopSimAudio()
  }, [simAudioMuted])

  // Unlock Web Audio automatically on first user gesture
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

  const [activeTab, setActiveTab] = useState<NavTab>('home')
  const [hoppers, setHoppers] = useState<Hopper[]>([])
  const [invSummary, setInvSummary] = useState<any>(null)
  const [orders, setOrders] = useState<Order[]>([])
  const [orderViewFilter, setOrderViewFilter] = useState<'active' | 'completed' | 'all'>('all')
  const [deliveries, setDeliveries] = useState<any[]>([])
  const [twinState, setTwinState] = useState<any>(null)
  const [simState, setSimState] = useState<any>(null)
  const [simEvents, setSimEvents] = useState<any[]>([])
  const [agentsLive, setAgentsLive] = useState<any>(null)
  const [telemetrySnap, setTelemetrySnap] = useState<any>(null)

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

          // Mechanical click/tick cues on ball dispense & box departure
          const isRunningFrame = (state.system_state || systemState) === 'RUNNING'
          const obsBalls: any[] = Array.isArray(state.observed_active_balls) ? state.observed_active_balls : []
          const nextBallIds = new Set<string>(obsBalls.map((b: any) => String(b.ball_id)))
          if (prevBallIdsRef.current === null) {
            prevBallIdsRef.current = nextBallIds
          } else {
            let newDispensed = false
            nextBallIds.forEach((id) => {
              if (!prevBallIdsRef.current!.has(id)) newDispensed = true
            })
            prevBallIdsRef.current = nextBallIds
            if (newDispensed && isRunningFrame) {
              playBallDispenseCue(simAudioMutedRef.current)
            }
          }

          const obsBoxes: any[] = Array.isArray(state.observed_boxes) ? state.observed_boxes : []
          if (!boxSoundSeededRef.current && obsBoxes.length > 0) {
            obsBoxes.forEach((bx: any) => prevBoxStatesRef.current.set(bx.id, bx.state))
            boxSoundSeededRef.current = true
          } else if (obsBoxes.length > 0) {
            let boxDeparted = false
            obsBoxes.forEach((bx: any) => {
              const prevSt = prevBoxStatesRef.current.get(bx.id)
              if (
                prevSt &&
                prevSt !== bx.state &&
                ((prevSt === 'STORAGE' && bx.state !== 'STORAGE') ||
                  (prevSt === 'FILLING' && (bx.state === 'BRANCH_RETURN' || bx.state === 'IN_TRANSIT')))
              ) {
                boxDeparted = true
              }
              prevBoxStatesRef.current.set(bx.id, bx.state)
            })
            if (boxDeparted && isRunningFrame) {
              playBoxDepartCue(simAudioMutedRef.current)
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

  // Continuous low gear/motor hum scaled by active conveyor belt speed
  useEffect(() => {
    const running = systemState === 'RUNNING' && isAuthorizedOps
    const beltSpeed = computeEffectiveBeltSpeed(twinState, simState, running)
    updateConveyorHum({
      systemRunning: running,
      conveyorSpeedMmS: beltSpeed,
      simMuted: simAudioMuted,
    })
  }, [systemState, isAuthorizedOps, twinState, simState, simAudioMuted])

  const fetchState = useCallback(async () => {
    if (!isAuthorizedOps) return

    const results = await Promise.allSettled([
      apiFetch('/system/status'),
      apiFetch('/system/readiness'),
      apiFetch('/system/simulation/state'),
      apiFetch('/system/simulation/events?limit=60'),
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
      apiFetch('/telemetry/snapshot'),
    ])

    const [
      rSys,
      rReady,
      rSim,
      rSimEv,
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
      rSnap,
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
    if (rSimEv.status === 'fulfilled' && Array.isArray(rSimEv.value?.events)) {
      setSimEvents(rSimEv.value.events)
    }

    if (rAlarms.status === 'fulfilled' && Array.isArray(rAlarms.value)) {
      const d = rAlarms.value
      setAlarms(d)
      const active = d.filter((a: any) => a.state === 'ACTIVE')
      setUnacknowledgedCount(active.length)

      const activeCriticals = active.filter((a: any) => a.severity === 'CRITICAL')
      const activeCritIds = new Set(activeCriticals.map((a: any) => a.alarm_id))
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
    if (rSnap.status === 'fulfilled') setTelemetrySnap(rSnap.value)
  }, [isAuthorizedOps])

  useEffect(() => {
    fetchState()
    const interval = setInterval(fetchState, 2000)
    return () => clearInterval(interval)
  }, [fetchState])

  const liveExecutionSourceOrders = useMemo(() => {
    if (Array.isArray(twinState?.active_orders)) {
      return twinState.active_orders
    }
    return orders
  }, [twinState?.active_orders, orders])

  // Derive Live Execution Plan & Mid-Order Line Switches
  useEffect(() => {
    const { activeOrders, newFeedEvents } = buildLiveExecutionSnapshot({
      orders: liveExecutionSourceOrders,
      simState,
      twinState,
      agentsLive,
      simEvents,
      tracker: executionTrackerRef.current,
    })
    setActiveExecutionOrders(activeOrders)

    if (newFeedEvents.length > 0) {
      setExecutionFeed((prev) => [...newFeedEvents.slice().reverse(), ...prev].slice(0, 45))
    }
  }, [liveExecutionSourceOrders, simState, twinState, agentsLive, simEvents])

  const startSystem = async () => {
    setSystemStarting(true)
    setApiError(null)
    await unlockAudioContext()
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
    await unlockAudioContext()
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

  const toggleCritAudio = () => {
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
  }

  const testCritBeep = () => {
    unlockAudioContext()
    audioEnabledRef.current = true
    audioMutedRef.current = false
    setAudioEnabled(true)
    setAudioMuted(false)
    playCriticalContinuousBeep(audioVolume)
  }

  const toggleSimAudio = () => {
    unlockAudioContext()
    setSimAudioMuted((prev) => {
      const next = !prev
      simAudioMutedRef.current = next
      if (next) stopSimAudio()
      return next
    })
  }

  const totalHopperBalls = hoppers.length > 0 ? hoppers.reduce((s, h) => s + h.available_balls, 0) : null
  const telemetryAgeS = lastFrameAtMs > 0 ? Math.max(0, Math.round((Date.now() - lastFrameAtMs) / 1000)) : null
  const batchCountdown = agentsLive?.intake_window?.remaining_seconds ?? 60

  const minFleetHealth = telemetrySnap?.fleet_health?.min_health
  const worstAssetId = telemetrySnap?.fleet_health?.worst_asset_id
  const latestWinner = agentsLive?.latest_comparison?.winning_agent
  const activeSchedulerLabel =
    latestWinner === 'rl_agent'
      ? 'RL PPO Agent'
      : latestWinner === 'rule_based'
      ? 'Rule-Based'
      : 'Main Arbiter'
  const avgCycleTime =
    deliveries.length > 0
      ? deliveries.reduce((acc, d) => acc + Number(d.elapsed_s || 0), 0) / deliveries.length
      : null

  const wsOrderSummary = twinState?.orders_summary
  const waitingOrdersCount =
    wsOrderSummary && typeof wsOrderSummary.waiting === 'number'
      ? wsOrderSummary.waiting
      : orders.filter((o) =>
          ['PENDING', 'ACCEPTED', 'QUEUED', 'SCHEDULED'].includes(String(o.state || '').toUpperCase()),
        ).length
  const inProgressOrdersCount =
    wsOrderSummary && typeof wsOrderSummary.in_progress === 'number'
      ? wsOrderSummary.in_progress
      : orders.filter((o) => String(o.state || '').toUpperCase() === 'IN_PRODUCTION').length
  const completedOrdersCount =
    wsOrderSummary && typeof wsOrderSummary.completed === 'number'
      ? Math.max(wsOrderSummary.completed, deliveries.length)
      : Math.max(
          orders.filter((o) => String(o.state || '').toUpperCase() === 'COMPLETED').length,
          deliveries.length,
        )

  const NAV_ITEMS: Array<{ id: NavTab; label: string }> = [
    { id: 'home', label: 'Home' },
    { id: 'orders', label: 'Orders' },
    { id: 'scenarios', label: 'Scenarios' },
    { id: 'agents', label: 'Scheduler / Agents' },
  ]

  return (
    <div className="min-h-screen bg-[#09090B] text-[#F4F4F5] flex flex-col">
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

      {/* Right-to-Left Slide-Out Telemetry & Graphs Drawer */}
      <TelemetryDrawer
        isOpen={isTelemetryDrawerOpen}
        onClose={() => setIsTelemetryDrawerOpen(false)}
        twinData={twinState}
        telemetrySnap={telemetrySnap}
        wsStatus={wsStatus}
        userRole={currentRole}
        onRefreshState={fetchState}
      />

      {/* Top Operations Status Bar */}
      <header className="sticky top-0 z-40 bg-[#09090B]/95 backdrop-blur-xl border-b border-[#27272A] px-4 lg:px-6 py-2.5 flex flex-wrap justify-between items-center gap-3">
        <div className="flex items-center gap-3">
          <button
            onClick={() => setMobileMenuOpen((v) => !v)}
            className="lg:hidden px-2.5 py-1.5 rounded-lg border border-[#27272A] bg-[#111113] text-xs text-zinc-300"
            aria-label="Toggle navigation"
          >
            ☰
          </button>
          <div className="flex items-center gap-2.5">
            <span className="w-2.5 h-2.5 rounded-full bg-orange-500" />
            <span className="font-display text-sm sm:text-base font-bold tracking-[0.12em] uppercase text-white">
              AUTOPACK OPS
            </span>
          </div>
          <span className="hidden xl:inline-block text-[11px] font-mono px-2.5 py-0.5 rounded-full bg-[#111113] border border-[#27272A] text-zinc-400">
            3 Lines · 19 Asset Groups · 6 Boxes
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-[11px] font-mono">
          {/* System Lifecycle + Admin-only Start/Pause/Stop */}
          <div className="flex items-center gap-1.5 bg-[#111113] border border-[#27272A] rounded-lg px-2.5 py-1">
            <span
              className={`w-2 h-2 rounded-full ${
                systemState === 'RUNNING'
                  ? 'bg-green-500 animate-pulse'
                  : systemState === 'STARTING' || systemState === 'PAUSED'
                  ? 'bg-yellow-400 animate-pulse'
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
                    className="px-2.5 py-0.5 rounded-md bg-orange-600 hover:bg-orange-500 text-white font-bold transition disabled:opacity-50"
                  >
                    {systemStarting ? 'Starting…' : 'START'}
                  </button>
                )}
                {systemState === 'RUNNING' && (
                  <>
                    <button
                      onClick={pauseSystem}
                      className="px-2 py-0.5 rounded-md bg-[#09090B] border border-[#27272A] hover:border-yellow-500/60 text-yellow-300 font-semibold transition"
                    >
                      PAUSE
                    </button>
                    <button
                      onClick={stopSystem}
                      disabled={systemStopping}
                      className="px-2 py-0.5 rounded-md bg-red-500/20 hover:bg-red-500/35 text-red-300 font-semibold transition disabled:opacity-50"
                    >
                      {systemStopping ? 'Stopping…' : 'STOP'}
                    </button>
                  </>
                )}
                {systemState === 'PAUSED' && (
                  <>
                    <button
                      onClick={resumeSystem}
                      className="px-2 py-0.5 rounded-md bg-green-500/20 hover:bg-green-500/35 text-green-300 font-semibold transition"
                    >
                      RESUME
                    </button>
                    <button
                      onClick={stopSystem}
                      disabled={systemStopping}
                      className="px-2 py-0.5 rounded-md bg-red-500/20 hover:bg-red-500/35 text-red-300 font-semibold transition disabled:opacity-50"
                    >
                      STOP
                    </button>
                  </>
                )}
              </>
            ) : (
              <span className="text-zinc-500 px-1">
                {currentRole === 'evaluator' ? 'READ-ONLY' : 'ADMIN'}
              </span>
            )}
          </div>

          {/* 60s Batch Countdown */}
          <div className="hidden sm:flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-[#111113] border border-[#27272A] text-zinc-300">
            <span className="text-zinc-500">BATCH</span>
            <span className="text-orange-400 font-bold">{batchCountdown}s</span>
          </div>

          {/* API + WS + Telemetry Freshness */}
          <div className="hidden md:flex items-center gap-2 px-2.5 py-1.5 rounded-lg bg-[#111113] border border-[#27272A]">
            <span className={apiConnected ? 'text-green-400' : 'text-red-400'}>
              API:{apiConnected ? 'OK' : 'DOWN'}
            </span>
            <span className="text-zinc-600">·</span>
            <span
              className={
                wsStatus === 'CONNECTED'
                  ? 'text-green-400'
                  : wsStatus === 'STALE'
                  ? 'text-yellow-400'
                  : 'text-orange-400'
              }
            >
              WS:{wsStatus}
            </span>
            {telemetryAgeS !== null && (
              <>
                <span className="text-zinc-600">·</span>
                <span className="text-zinc-400">{telemetryAgeS}s</span>
              </>
            )}
          </div>

          {/* Telemetry / Graphs Drawer Button */}
          <button
            type="button"
            onClick={() => setIsTelemetryDrawerOpen(true)}
            className="px-2.5 py-1.5 rounded-lg bg-orange-600/15 hover:bg-orange-600/25 border border-orange-500/40 text-orange-300 font-semibold transition flex items-center gap-1.5"
          >
            <svg className="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
              <path strokeLinecap="round" strokeLinejoin="round" d="M3 13.125C3 12.504 3.504 12 4.125 12h2.25c.621 0 1.125.504 1.125 1.125v6.75C7.5 20.496 6.996 21 6.375 21h-2.25A1.125 1.125 0 013 19.875v-6.75zM9.75 8.625c0-.621.504-1.125 1.125-1.125h2.25c.621 0 1.125.504 1.125 1.125v11.25c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V8.625zM16.5 4.125c0-.621.504-1.125 1.125-1.125h2.25C20.496 3 21 3.504 21 4.125v15.75c0 .621-.504 1.125-1.125 1.125h-2.25a1.125 1.125 0 01-1.125-1.125V4.125z" />
            </svg>
            <span>Graphs</span>
          </button>

          {/* Header Alerts Bell Dropdown */}
          <HeaderAlertsDropdown
            alarms={alarms}
            protectionStatus={protectionStatus}
            unacknowledgedCount={unacknowledgedCount}
            canWriteOps={canWriteOps}
            audioEnabled={audioEnabled}
            audioMuted={audioMuted}
            audioVolume={audioVolume}
            onAckAlarm={ackAlarm}
            onClearAlarm={clearAlarm}
            onApproveRestart={approveAssetRestart}
            onToggleCritAudio={toggleCritAudio}
            onTestCritBeep={testCritBeep}
            onChangeCritVolume={setAudioVolume}
          />

          {/* Sim Audio Mute/Unmute Toggle (Independent from Critical Alarm Audio) */}
          <button
            type="button"
            onClick={toggleSimAudio}
            title="Mechanical conveyor hum, dispense ticks, and box depart cues (independent from Critical Alarms)"
            className={`px-2.5 py-1.5 rounded-lg border transition flex items-center gap-1.5 ${
              !simAudioMuted
                ? 'bg-orange-600/15 border-orange-500/40 text-orange-300'
                : 'bg-[#111113] border-[#27272A] text-zinc-400 hover:text-white'
            }`}
          >
            <svg className="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
              {!simAudioMuted ? (
                <path strokeLinecap="round" strokeLinejoin="round" d="M19.114 5.636a9 9 0 010 12.728M16.463 8.288a5.25 5.25 0 010 7.424M6.75 8.25l4.72-4.72a.75.75 0 011.28.53v15.88a.75.75 0 01-1.28.53l-4.72-4.72H4.51c-.88 0-1.704-.507-1.938-1.354A9.01 9.01 0 012.25 12c0-.83.112-1.633.322-2.396C2.806 8.756 3.63 8.25 4.51 8.25H6.75z" />
              ) : (
                <path strokeLinecap="round" strokeLinejoin="round" d="M17.25 9.75L19.5 12m0 0l2.25 2.25M19.5 12l2.25-2.25M19.5 12l-2.25 2.25m-10.5-6l4.72-4.72a.75.75 0 011.28.531V19.94a.75.75 0 01-1.28.53l-4.72-4.72H4.51c-.88 0-1.704-.506-1.938-1.354A9.01 9.01 0 012.25 12c0-.83.112-1.633.322-2.395C2.806 8.757 3.63 8.25 4.51 8.25H6.75z" />
              )}
            </svg>
            <span className="hidden sm:inline">{simAudioMuted ? 'Sim Muted' : 'Sim Audio'}</span>
          </button>

          {/* Critical Alarm Audio Toggle (Independent from Sim Audio) */}
          <button
            type="button"
            onClick={toggleCritAudio}
            title="CRITICAL alarm beep (5s tone, independent from Sim Audio)"
            className={`px-2.5 py-1.5 rounded-lg border transition ${
              audioEnabled && !audioMuted
                ? 'bg-red-500/15 border-red-500/40 text-red-300'
                : 'bg-[#111113] border-[#27272A] text-zinc-400 hover:text-white'
            }`}
          >
            {audioEnabled ? (audioMuted ? 'Crit Muted' : 'Crit Audio ON') : 'Enable Crit'}
          </button>

          {/* Role & Account */}
          <button
            onClick={() => setIsLoginModalOpen(true)}
            className="flex items-center gap-2 px-2.5 py-1.5 rounded-lg bg-[#111113] hover:bg-[#141417] border border-[#27272A] text-zinc-200 transition"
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
        {/* Minimal Left Sidebar (Core Operational Views Only) */}
        <aside
          className={`${
            mobileMenuOpen ? 'fixed inset-y-14 left-0 z-30 flex' : 'hidden lg:flex'
          } w-52 xl:w-56 shrink-0 bg-[#09090B] border-r border-[#27272A] p-3 flex-col gap-1 overflow-y-auto`}
        >
          <div className="px-3 py-1.5 text-[10px] font-mono uppercase tracking-widest text-zinc-500">
            Operations
          </div>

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
                    ? 'bg-orange-600/15 text-orange-400 border border-orange-500/40 font-semibold'
                    : 'text-zinc-400 hover:bg-[#111113] hover:text-zinc-100 border border-transparent'
                }`}
              >
                <span className="truncate">{item.label}</span>
              </button>
            )
          })}

          <div className="mt-auto pt-4">
            <div className="p-3.5 bg-[#111113] rounded-xl border border-[#27272A] text-[11px] font-mono text-zinc-400 space-y-1.5">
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
                <span className={invSummary?.conservation_verified === false ? 'text-red-400' : 'text-green-400'}>
                  {invSummary ? (invSummary.conservation_verified ? '3,528 OK' : 'CHECK') : '—'}
                </span>
              </div>
            </div>
          </div>
        </aside>

        {/* Main Content Canvas */}
        <main className="flex-1 overflow-y-auto p-5 sm:p-6 lg:p-7 min-w-0">
          {!isAuthorizedOps ? (
            <div className="max-w-lg mx-auto mt-16 bg-[#111113] border border-[#27272A] rounded-2xl p-8 text-center space-y-4">
              <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">
                Operations Authentication
              </span>
              <h2 className="text-2xl font-bold text-white">Sign in to inspect factory operations</h2>
              <p className="text-xs text-zinc-400">
                Authorized credentials (Admin, Operator, Evaluator, or Viewer) are required to stream live telemetry and view the 3D factory.
              </p>
              <button
                onClick={() => setIsLoginModalOpen(true)}
                className="px-6 py-2.5 rounded-xl bg-orange-600 hover:bg-orange-500 text-white font-semibold text-xs transition"
              >
                Open Sign In
              </button>
            </div>
          ) : (
            <>
              {/* 1. HOME DASHBOARD */}
              {activeTab === 'home' && (
                <div className="space-y-6">
                  {/* Pre-Start Readiness Checklist */}
                  {systemState !== 'RUNNING' && (
                    <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-5 space-y-3.5">
                      <div className="flex flex-wrap justify-between items-center gap-3">
                        <div>
                          <h2 className="text-sm font-bold text-white">
                            System {systemState} — Pre-Start Readiness Verification
                          </h2>
                          <p className="text-xs text-zinc-400 mt-0.5">
                            {isAdmin
                              ? 'All verified subsystems activate together upon pressing START SYSTEM.'
                              : 'Awaiting administrator START SYSTEM. Factory geometry remains stationary.'}
                          </p>
                        </div>
                        {isAdmin && (systemState === 'STOPPED' || systemState === 'ERROR') && (
                          <button
                            onClick={startSystem}
                            disabled={systemStarting}
                            className="px-4 py-2 rounded-xl bg-orange-600 hover:bg-orange-500 text-white font-bold text-xs transition"
                          >
                            {systemStarting ? 'Starting…' : 'START SYSTEM'}
                          </button>
                        )}
                      </div>
                      {readiness?.readiness_checks && (
                        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5 text-[11px] font-mono">
                          {readiness.readiness_checks.map((chk: any) => (
                            <div
                              key={chk.name}
                              className="bg-[#09090B] border border-[#27272A] rounded-lg px-3 py-2 flex items-center justify-between gap-2"
                            >
                              <span className="text-zinc-300 truncate">{chk.name}</span>
                              <span
                                className={
                                  chk.passed === true
                                    ? 'text-green-400 font-bold'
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

                  {/* Top Row: Evenly Spaced 4-Column KPI Strip */}
                  <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-5">
                    <div className="bg-[#111113] border border-[#27272A] p-5 rounded-2xl flex flex-col justify-between space-y-2">
                      <div className="text-[10px] font-mono text-zinc-400 uppercase tracking-wider">
                        Active Orders
                      </div>
                      <div className="text-2xl font-bold font-mono text-white">
                        {waitingOrdersCount} Waiting
                      </div>
                      <div className="text-[11px] font-mono text-orange-400 truncate">
                        In Progress: {inProgressOrdersCount} · Done: {completedOrdersCount} · Boxes: {twinState?.observed_box_count ?? 0}/6
                      </div>
                    </div>

                    <div className="bg-[#111113] border border-[#27272A] p-5 rounded-2xl flex flex-col justify-between space-y-2">
                      <div className="text-[10px] font-mono text-zinc-400 uppercase tracking-wider">
                        Throughput
                      </div>
                      <div className="text-2xl font-bold font-mono text-white">
                        {completedOrdersCount} Delivered
                      </div>
                      <div className="text-[11px] font-mono text-zinc-400 truncate">
                        {avgCycleTime !== null
                          ? `Avg Cycle: ${avgCycleTime.toFixed(1)}s`
                          : `Batch Window: ${batchCountdown}s`}
                      </div>
                    </div>

                    <div className="bg-[#111113] border border-[#27272A] p-5 rounded-2xl flex flex-col justify-between space-y-2">
                      <div className="text-[10px] font-mono text-zinc-400 uppercase tracking-wider">
                        Line Health Summary
                      </div>
                      <div
                        className={`text-2xl font-bold font-mono ${
                          minFleetHealth == null
                            ? 'text-green-400'
                            : Number(minFleetHealth) < 60
                            ? 'text-red-400'
                            : Number(minFleetHealth) < 85
                            ? 'text-yellow-400'
                            : 'text-green-400'
                        }`}
                      >
                        {minFleetHealth != null ? `${Number(minFleetHealth).toFixed(1)}%` : '100.0%'}
                      </div>
                      <div className="text-[11px] font-mono text-zinc-400 truncate">
                        {worstAssetId || 'All 19 Assets Nominal'}
                      </div>
                    </div>

                    <div className="bg-[#111113] border border-[#27272A] p-5 rounded-2xl flex flex-col justify-between space-y-2">
                      <div className="text-[10px] font-mono text-zinc-400 uppercase tracking-wider">
                        Active Scheduler
                      </div>
                      <div className="text-2xl font-bold font-mono text-orange-400 truncate">
                        {activeSchedulerLabel}
                      </div>
                      <div className="text-[11px] font-mono text-zinc-400 truncate">
                        {agentsLive?.coordinator_state || 'STOPPED'} · Queue: {agentsLive?.fifo_queue_depth ?? 0}
                      </div>
                    </div>
                  </div>

                  {/* Middle Row: Full-Width Unobstructed 3D Simulation Viewport */}
                  <div className="w-full">
                    <DigitalTwin3DView
                      twinData={twinState}
                      hoppers={hoppers}
                      systemRunning={systemState === 'RUNNING'}
                      wsStatus={wsStatus}
                      userRole={currentRole}
                      heightClass="h-[460px] lg:h-[520px]"
                    />
                  </div>

                  {/* Bottom Row: Balanced 2-Column Grid (Live Execution Plan + Production Line & Hopper Status) */}
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 items-stretch">
                    <div className="min-w-0">
                      <LiveExecutionPlanPanel
                        activeOrders={activeExecutionOrders}
                        feedEvents={executionFeed}
                        onViewAllOrders={() => setActiveTab('orders')}
                      />
                    </div>

                    <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-5 flex flex-col justify-between gap-4 min-h-[500px] lg:h-[540px] min-w-0">
                      <div className="flex items-center justify-between gap-2 pb-3 border-b border-[#27272A] shrink-0">
                        <div className="flex items-center gap-2.5 min-w-0">
                          <span className="w-2.5 h-2.5 rounded-full bg-orange-500" />
                          <h2 className="text-sm font-bold text-white truncate">
                            Production Line &amp; Hopper Status
                          </h2>
                        </div>
                        <span className="text-[10px] font-mono px-2.5 py-0.5 rounded-full bg-[#09090B] border border-[#27272A] text-zinc-400 shrink-0">
                          3 Lines · 12 Hoppers
                        </span>
                      </div>

                      <div className="flex-1 flex flex-col justify-between gap-3.5 overflow-y-auto pr-0.5">
                        {[1, 2, 3].map((line) => {
                          const lineData = twinState?.lines?.[String(line)]
                          const lineConv = telemetrySnap?.assets?.[`L${line}_PRODUCT_CONVEYOR`]
                          return (
                            <div
                              key={line}
                              className="bg-[#09090B] border border-[#27272A] rounded-xl p-4 space-y-3"
                            >
                              <div className="flex flex-wrap justify-between items-center gap-2">
                                <div className="flex items-center gap-3">
                                  <h3 className="font-bold text-sm text-white">Line {line}</h3>
                                  <span className="text-xs font-mono text-zinc-400">
                                    Temp:{' '}
                                    <strong className="text-zinc-200">
                                      {lineConv?.signals?.temperature_c?.value != null
                                        ? `${Number(lineConv.signals.temperature_c.value).toFixed(1)} °C`
                                        : lineData?.temperature_c != null
                                        ? `${Number(lineData.temperature_c).toFixed(1)} °C`
                                        : '—'}
                                    </strong>
                                  </span>
                                  <span className="text-xs font-mono text-zinc-400">
                                    Util:{' '}
                                    <strong className="text-orange-400">
                                      {lineData?.utilization != null ? `${(lineData.utilization * 100).toFixed(0)}%` : '0%'}
                                    </strong>
                                  </span>
                                </div>
                                <span
                                  className={`text-[10px] font-mono px-2.5 py-0.5 rounded-full border font-semibold ${
                                    lineData?.condition === 'HEALTHY' || !lineData
                                      ? 'bg-green-500/10 border-green-500/30 text-green-400'
                                      : lineData?.condition === 'TRIPPED' ||
                                        lineData?.condition === 'PROTECTED_STOP' ||
                                        lineData?.status === 'FAULTED'
                                      ? 'bg-red-500/15 border-red-500/40 text-red-300'
                                      : lineData?.condition === 'SENSOR_LOST' ||
                                        lineData?.condition === 'STALE' ||
                                        lineData?.condition === 'UNCERTAIN'
                                      ? 'bg-yellow-500/15 border-yellow-500/40 text-yellow-300'
                                      : 'bg-orange-500/15 border-orange-500/40 text-orange-300'
                                  }`}
                                >
                                  {lineData?.status || 'READY'}
                                </span>
                              </div>

                              <div className="grid grid-cols-4 gap-2.5 pt-2.5 border-t border-[#222226]">
                                {['P1', 'P2', 'P3', 'P4'].map((p) => {
                                  const h = hoppers.find((hp) => hp.line === line && hp.product === p)
                                  return (
                                    <div
                                      key={p}
                                      className="p-2 bg-[#111113] rounded-lg text-center border border-[#222226]"
                                    >
                                      <div className="flex items-center justify-center gap-1.5">
                                        <span
                                          className="w-2 h-2 rounded-full inline-block"
                                          style={{ backgroundColor: PRODUCT_COLORS[p] }}
                                        />
                                        <span className="text-[11px] font-mono font-bold text-zinc-200">{p}</span>
                                      </div>
                                      <div className="text-xs font-mono text-zinc-300 mt-0.5">
                                        {h?.available_balls ?? '—'}
                                      </div>
                                    </div>
                                  )
                                })}
                              </div>
                            </div>
                          )
                        })}
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {/* 2. ORDERS */}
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
                              ? 'bg-orange-600 text-white border-orange-500 font-semibold'
                              : 'bg-[#111113] text-zinc-400 border-[#27272A] hover:text-white'
                          }`}
                        >
                          {f}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="bg-[#111113] border border-[#27272A] rounded-2xl overflow-x-auto">
                    <table className="w-full text-left text-xs">
                      <thead className="bg-[#09090B] text-zinc-400 uppercase font-mono text-[10px] border-b border-[#27272A]">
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
                      <tbody className="divide-y divide-[#222226] font-mono">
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
                                      ? 'bg-green-500/15 text-green-300'
                                      : o.state === 'IN_PRODUCTION'
                                      ? 'bg-orange-500/15 text-orange-300'
                                      : o.state === 'CANCELLED'
                                      ? 'bg-red-500/15 text-red-300'
                                      : 'bg-zinc-900 text-zinc-300 border border-[#27272A]'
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
                  <div className="bg-[#111113] border border-[#27272A] rounded-2xl overflow-x-auto">
                    <div className="px-5 py-3.5 border-b border-[#27272A] text-sm font-bold text-white">
                      Delivered &amp; Archived History ({deliveries.length})
                    </div>
                    <table className="w-full text-left text-xs font-mono">
                      <thead className="bg-[#09090B] text-zinc-400 uppercase text-[10px] border-b border-[#27272A]">
                        <tr>
                          <th className="p-3">Delivery ID</th>
                          <th className="p-3">Order ID</th>
                          <th className="p-3">Box</th>
                          <th className="p-3">Delivered Qty</th>
                          <th className="p-3">Cycle Time</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[#222226]">
                        {deliveries.length === 0 ? (
                          <tr>
                            <td colSpan={5} className="p-5 text-center text-zinc-500">No completed deliveries archived yet.</td>
                          </tr>
                        ) : (
                          deliveries.map((d: any) => (
                            <tr key={d.delivery_id}>
                              <td className="p-3 text-green-400">{d.delivery_id}</td>
                              <td className="p-3 text-white">{d.order_id}</td>
                              <td className="p-3 text-zinc-400">{d.box_id}</td>
                              <td className="p-3 text-zinc-200">{d.delivered_qty} spheres</td>
                              <td className="p-3 text-orange-400">{Number(d.elapsed_s).toFixed(2)}s</td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* 3. SCENARIOS */}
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
                        className="px-4 py-2 bg-orange-600 hover:bg-orange-500 text-white text-xs font-bold rounded-xl transition"
                      >
                        End Scenario &amp; Restore Baseline
                      </button>
                    )}
                  </div>

                  {liveScenarioStatus?.active_scenario && (
                    <div className="bg-orange-950/30 border border-orange-500/50 rounded-2xl p-4 flex flex-wrap justify-between items-center gap-4 text-xs">
                      <div>
                        <div className="font-bold text-orange-300 text-sm">
                          ACTIVE SCENARIO: {liveScenarioStatus.active_scenario.name} ({liveScenarioStatus.active_scenario.target_asset_id})
                        </div>
                        <div className="text-zinc-300 font-mono mt-1">
                          {liveScenarioStatus.active_scenario.safe_boundary} · {liveScenarioStatus.active_scenario.expected_sensor_effects}
                        </div>
                      </div>
                      {canWriteOps && (
                        <button onClick={restoreLiveScenario} className="px-3.5 py-1.5 bg-orange-600 hover:bg-orange-500 text-white font-bold rounded-xl">
                          End &amp; Restore
                        </button>
                      )}
                    </div>
                  )}

                  {liveScenarioMsg && (
                    <div className="bg-[#111113] border border-orange-500/40 rounded-xl p-3 text-xs font-mono text-orange-200">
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
                            ? 'bg-orange-600 text-white border-orange-500 font-semibold'
                            : 'bg-[#111113] border-[#27272A] text-zinc-400 hover:text-white'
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
                          <div key={s.scenario_id} className="bg-[#111113] border border-[#27272A] p-4 rounded-2xl flex flex-col justify-between space-y-3">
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
                                      ? 'bg-yellow-500/15 text-yellow-300 border border-yellow-500/30'
                                      : 'bg-[#09090B] text-zinc-300 border border-[#27272A]'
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
                                className="bg-[#09090B] border border-[#27272A] rounded-xl px-2.5 py-1.5 text-xs font-mono text-zinc-200 w-full mt-1 focus:outline-none focus:border-orange-500"
                              >
                                {(s.allowed_targets || [s.default_target_asset]).map((t: string) => (
                                  <option key={t} value={t}>{t}</option>
                                ))}
                              </select>
                            </div>
                            <button
                              onClick={() => applyLiveScenario(s.scenario_id, selectedTarget)}
                              disabled={!canWriteOps || blockedByActive}
                              className="w-full py-2 bg-orange-600 hover:bg-orange-500 disabled:bg-[#09090B] disabled:text-zinc-500 text-white text-xs font-semibold rounded-xl transition"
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
                  <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-5 space-y-4">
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
                            className="px-3 py-1.5 bg-[#09090B] hover:border-orange-500/60 border border-[#27272A] text-xs font-mono rounded-xl text-zinc-200 disabled:opacity-40"
                          >
                            {pid}
                          </button>
                        ))}
                      </div>
                    </div>
                    {scenarioResult && (
                      <div className="bg-[#09090B] border border-[#27272A] rounded-xl p-4 grid grid-cols-2 sm:grid-cols-4 gap-4 text-xs font-mono">
                        <div>Orders: <span className="font-bold text-white">{scenarioResult.total_orders}</span></div>
                        <div>On-Time: <span className="font-bold text-green-400">{scenarioResult.on_time_percentage?.toFixed(1)}%</span></div>
                        <div>Avg Cycle: <span className="font-bold text-white">{scenarioResult.average_cycle_time_s}s</span></div>
                        <div>Thermal Trips: <span className="font-bold text-orange-400">{scenarioResult.thermal_trips}</span></div>
                      </div>
                    )}
                  </div>

                  {/* Operating Conditions Register */}
                  <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-5 space-y-4">
                    <div className="flex flex-wrap justify-between items-center gap-3">
                      <div>
                        <h3 className="font-bold text-white text-sm">Operating Conditions Register</h3>
                        <p className="text-xs text-zinc-400">Applied directly to simulation model. Locked while RUNNING.</p>
                      </div>
                      {canWriteOps && (
                        <button
                          onClick={saveOperatingConditions}
                          disabled={systemState === 'RUNNING'}
                          className="px-4 py-2 rounded-xl bg-orange-600 hover:bg-orange-500 disabled:opacity-40 text-white font-bold text-xs transition"
                        >
                          Save &amp; Apply
                        </button>
                      )}
                    </div>
                    {conditionsStatus && (
                      <div className="text-xs font-mono text-orange-300 bg-[#09090B] border border-orange-500/30 rounded-xl p-3">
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
                        <div key={field.label} className="bg-[#09090B] border border-[#27272A] rounded-xl p-3.5 space-y-1.5">
                          <label className="text-zinc-400 font-mono block">{field.label}</label>
                          <input
                            type="number"
                            value={field.val}
                            disabled={systemState === 'RUNNING' || !canWriteOps}
                            onChange={(e) => field.set(parseFloat(e.target.value))}
                            className="w-full bg-[#111113] border border-[#27272A] rounded-lg p-2 font-mono text-white disabled:opacity-50 focus:outline-none focus:border-orange-500"
                          />
                        </div>
                      ))}
                    </div>
                  </div>
                </div>
              )}

              {/* 4. SCHEDULER / AGENT COMPARISON */}
              {activeTab === 'agents' && (
                <AgentsDashboard userRole={currentRole || 'viewer'} systemState={systemState} />
              )}
            </>
          )}
        </main>
      </div>
    </div>
  )
}
