export interface OrderRecord {
  order_id: string
  items: Record<string, number>
  order_type: string
  state: string
  total_paise?: number
  customer_status?: string
  batch_id?: string | null
  box_id?: string | null
  created_at: number
}

export interface ExecutionOrderView {
  orderId: string
  shortId: string
  orderType: string
  state: string
  boxId: string | null
  assignedLine: number | null
  plannedLines: number[]
  filledBalls: number
  totalBalls: number
  progressPct: number
  isLineFaulted: boolean
  locationLabel: string
}

export interface MergedOrderView extends OrderRecord {
  total_paise: number
  assignedLine: number | null
  plannedLines: number[]
  filledBalls: number
  totalBalls: number
  progressPct: number
  isLineFaulted: boolean
}

export type ExecutionFeedKind = 'assignment' | 'line_switch' | 'fault'

export interface ExecutionFeedEvent {
  id: string
  timestampMs: number
  kind: ExecutionFeedKind
  orderId: string
  fromLine?: number | null
  toLine?: number | null
  reason?: string
  text: string
}

export interface ExecutionTrackerState {
  orderLines: Record<string, { initialLine: number | null; currentLine: number | null }>
  seenKeys: Set<string>
  seeded: boolean
}

const EXECUTING_STATES = new Set([
  'IN_PRODUCTION',
  'IN_PROGRESS',
  'EXECUTING',
  'DISPATCHED',
  'FILLING',
])

const TERMINAL_STATES = new Set(['COMPLETED', 'CANCELLED', 'FAILED'])

export function createExecutionTrackerState(): ExecutionTrackerState {
  return {
    orderLines: {},
    seenKeys: new Set<string>(),
    seeded: false,
  }
}

export function shortOrderLabel(orderId: string): string {
  const cleaned = String(orderId || '').trim()
  if (!cleaned) return '#—'
  if (cleaned.startsWith('#')) return cleaned
  const tail = cleaned.replace(/^(order[-_]?|ord[-_]?)/i, '')
  return `#${tail}`
}

export function extractLineFromNodeOrEdge(node?: string | null, edge?: string | null): number | null {
  const sources = [node || '', edge || '']
  for (const s of sources) {
    const matchL =
      s.match(/\bL([123])(?![0-9])/i) ||
      s.match(/br([123])(?![0-9])/i) ||
      s.match(/LINE_([123])(?![0-9])/i)
    if (matchL) {
      const ln = Number(matchL[1])
      if (ln === 1 || ln === 2 || ln === 3) return ln
    }
  }
  return null
}

function isLineFaultedInTwin(twinState: any, line: number | null): boolean {
  if (!line || !twinState?.lines) return false
  const l = twinState.lines[String(line)]
  if (!l) return false
  return (
    l.status === 'FAULTED' ||
    l.condition === 'TRIPPED' ||
    l.condition === 'PROTECTED_STOP' ||
    l.condition === 'CRITICAL'
  )
}

function extractPlannedLinesByOrder(agentsLive: any): Record<string, number[]> {
  const out: Record<string, number[]> = {}
  const latest = agentsLive?.latest_comparison
  if (!latest) return out
  const winningPlan =
    latest.winning_agent === 'rl_agent'
      ? latest.rl_plan
      : latest.winning_agent === 'rule_based'
      ? latest.rule_plan
      : latest.rl_plan || latest.rule_plan
  const allocations = winningPlan?.allocations || []
  for (const al of allocations) {
    if (al?.order_id && Array.isArray(al.line_sequence)) {
      const lines = al.line_sequence
        .map((n: unknown) => Number(n))
        .filter((n: number) => n === 1 || n === 2 || n === 3)
      if (lines.length > 0) {
        out[al.order_id] = lines
      }
    }
  }
  return out
}

function buildBoxAndEventLookups(simState: any, twinState: any, simEvents: any[]) {
  const simBoxes: any[] = Array.isArray(simState?.boxes) ? simState.boxes : []
  const obsBoxes: any[] = Array.isArray(twinState?.observed_boxes) ? twinState.observed_boxes : []
  const obsBoxById = new Map<string, any>(obsBoxes.map((b) => [b.id, b]))
  const simBoxByOrder = new Map<string, any>()
  const simBoxById = new Map<string, any>()
  for (const bx of simBoxes) {
    simBoxById.set(bx.id, bx)
    if (bx.order_id) simBoxByOrder.set(bx.order_id, bx)
  }

  const latestLineEventByOrder = new Map<string, number>()
  const releasedLinesByOrder = new Map<string, number[]>()
  const sortedEvents = [...(simEvents || [])].sort(
    (a, b) => Number(a?.timestamp_us ?? a?.sim_tick_us ?? 0) - Number(b?.timestamp_us ?? b?.sim_tick_us ?? 0),
  )

  for (const ev of sortedEvents) {
    const etype = ev?.event_type
    const oid = ev?.order_id
    if (etype === 'BOX_RELEASED' && oid) {
      const seq = Array.isArray(ev?.payload?.lines_sequence)
        ? ev.payload.lines_sequence.map(Number).filter((n: number) => n === 1 || n === 2 || n === 3)
        : []
      if (seq.length > 0) {
        releasedLinesByOrder.set(oid, seq)
      }
    } else if (etype === 'STATION_ARRIVAL' && oid) {
      const ln = Number(ev?.payload?.line)
      if (ln === 1 || ln === 2 || ln === 3) {
        latestLineEventByOrder.set(oid, ln)
      }
    }
  }

  return {
    obsBoxById,
    simBoxByOrder,
    simBoxById,
    latestLineEventByOrder,
    releasedLinesByOrder,
    sortedEvents,
  }
}

export function buildLiveExecutionSnapshot(params: {
  orders: OrderRecord[]
  simState: any
  twinState: any
  agentsLive: any
  simEvents: any[]
  tracker: ExecutionTrackerState
  nowMs?: number
}): {
  activeOrders: ExecutionOrderView[]
  newFeedEvents: ExecutionFeedEvent[]
} {
  const { orders, simState, twinState, agentsLive, simEvents, tracker } = params
  const nowMs = params.nowMs ?? Date.now()

  const {
    obsBoxById,
    simBoxByOrder,
    simBoxById,
    latestLineEventByOrder,
    releasedLinesByOrder,
    sortedEvents,
  } = buildBoxAndEventLookups(simState, twinState, simEvents)

  const plannedByOrder = extractPlannedLinesByOrder(agentsLive)

  const newFeedEvents: ExecutionFeedEvent[] = []
  const pushUniqueEvent = (ev: ExecutionFeedEvent) => {
    if (tracker.seenKeys.has(ev.id)) return
    tracker.seenKeys.add(ev.id)
    newFeedEvents.push(ev)
  }

  // Strictly emit real-time execution fault handoffs (exclude order-created/submitted/queued/delivery ledger events)
  for (const ev of sortedEvents) {
    const etype = ev?.event_type
    const oid = ev?.order_id
    if (etype === 'ASSET_PROTECTED_STOP') {
      const entity = String(ev?.entity || '')
      const ln = extractLineFromNodeOrEdge(entity, null)
      const tick = ev?.timestamp_us ?? ev?.sim_tick_us ?? ''
      const key = `prot:${tick}:${entity}`
      const reason = ev?.payload?.protection_reason || 'Protective stop triggered'
      pushUniqueEvent({
        id: key,
        timestampMs: nowMs,
        kind: 'fault',
        orderId: oid || entity,
        fromLine: ln,
        reason,
        text: `${ln ? `Line ${ln}` : entity} fault handoff: ${reason}`,
      })
    }
  }

  // Clean up completed/cancelled/failed orders from tracker
  for (const o of orders || []) {
    const st = String(o.state || '').toUpperCase()
    if (TERMINAL_STATES.has(st) && tracker.orderLines[o.order_id]) {
      delete tracker.orderLines[o.order_id]
    }
  }

  // Include only orders actively executing (exclude PENDING / ACCEPTED / QUEUED / terminal ledger rows)
  const executingRaw = (orders || []).filter((o) => {
    const stateUpper = String(o.state || '').toUpperCase()
    if (TERMINAL_STATES.has(stateUpper)) return false
    const simBx = simBoxByOrder.get(o.order_id) || (o.box_id ? simBoxById.get(o.box_id) : undefined)
    const obsBx = simBx ? obsBoxById.get(simBx.id) : o.box_id ? obsBoxById.get(o.box_id) : undefined
    const activeBx = obsBx || simBx
    const hasActiveBox = Boolean(
      activeBx && String(activeBx.state || '').toUpperCase() !== 'STORAGE',
    )
    return EXECUTING_STATES.has(stateUpper) || hasActiveBox
  })

  const activeOrders: ExecutionOrderView[] = executingRaw.map((o) => {
    const simBx = simBoxByOrder.get(o.order_id) || (o.box_id ? simBoxById.get(o.box_id) : undefined)
    const obsBx = simBx ? obsBoxById.get(simBx.id) : o.box_id ? obsBoxById.get(o.box_id) : undefined
    const activeBx = obsBx || simBx

    const totalBalls = Math.max(
      1,
      Object.values(o.items || {}).reduce((acc, v) => acc + Number(v || 0), 0),
    )
    const filledBalls = Math.max(0, Math.min(totalBalls, Number(activeBx?.fill_count ?? 0)))
    const progressPct = Math.min(100, Math.round((filledBalls / totalBalls) * 100))

    const plannedLines =
      releasedLinesByOrder.get(o.order_id) ||
      plannedByOrder[o.order_id] ||
      []

    const nodeLine = extractLineFromNodeOrEdge(activeBx?.current_node, simBx?.current_edge)
    const eventLine = latestLineEventByOrder.get(o.order_id) ?? null
    const assignedLine = nodeLine ?? eventLine ?? (plannedLines[0] ?? null)

    const prevTrack = tracker.orderLines[o.order_id]
    const shortId = shortOrderLabel(o.order_id)

    if (assignedLine !== null) {
      if (!prevTrack || prevTrack.currentLine === null) {
        tracker.orderLines[o.order_id] = {
          initialLine: assignedLine,
          currentLine: assignedLine,
        }
        pushUniqueEvent({
          id: `assign:${o.order_id}:L${assignedLine}`,
          timestampMs: nowMs,
          kind: 'assignment',
          orderId: o.order_id,
          toLine: assignedLine,
          text: `Order ${shortId} assigned -> Line ${assignedLine}${
            activeBx?.id ? ` (${activeBx.id} · ${totalBalls} balls)` : ` (${totalBalls} balls)`
          }`,
        })
      } else if (prevTrack.currentLine !== assignedLine) {
        const fromLine = prevTrack.currentLine
        const faulted = isLineFaultedInTwin(twinState, fromLine)
        const reason = faulted ? `Line ${fromLine} fault handoff` : 'Line reroute'
        prevTrack.currentLine = assignedLine
        pushUniqueEvent({
          id: `switch:${o.order_id}:L${fromLine}->L${assignedLine}:${tracker.seenKeys.size}`,
          timestampMs: nowMs,
          kind: 'line_switch',
          orderId: o.order_id,
          fromLine,
          toLine: assignedLine,
          reason,
          text: `Order ${shortId} shifted Line ${fromLine} -> Line ${assignedLine} (${reason})`,
        })
      }
    }

    const isLineFaulted = isLineFaultedInTwin(twinState, assignedLine)
    const locationLabel = activeBx?.current_node || o.state

    return {
      orderId: o.order_id,
      shortId,
      orderType: o.order_type || 'standard',
      state: o.state,
      boxId: activeBx?.id || o.box_id || null,
      assignedLine,
      plannedLines,
      filledBalls,
      totalBalls,
      progressPct,
      isLineFaulted,
      locationLabel,
    }
  })

  if (!tracker.seeded) {
    tracker.seeded = true
  }

  return { activeOrders, newFeedEvents }
}

export function mergeOrdersWithLiveState(params: {
  fetchedOrders: OrderRecord[]
  wsActiveOrders?: any[]
  deliveries?: any[]
  simState?: any
  twinState?: any
  agentsLive?: any
  simEvents?: any[]
}): MergedOrderView[] {
  const {
    fetchedOrders,
    wsActiveOrders,
    deliveries,
    simState,
    twinState,
    agentsLive,
    simEvents = [],
  } = params

  const deliveredOrderIds = new Set<string>(
    Array.isArray(deliveries) ? deliveries.map((d: any) => String(d?.order_id || '')) : [],
  )

  const {
    obsBoxById,
    simBoxByOrder,
    simBoxById,
    latestLineEventByOrder,
    releasedLinesByOrder,
  } = buildBoxAndEventLookups(simState, twinState, simEvents)

  const plannedByOrder = extractPlannedLinesByOrder(agentsLive)

  const byId = new Map<string, OrderRecord>()
  for (const ord of fetchedOrders || []) {
    if (!ord?.order_id) continue
    byId.set(ord.order_id, { ...ord })
  }

  if (Array.isArray(wsActiveOrders)) {
    for (const ao of wsActiveOrders) {
      if (!ao?.order_id) continue
      const existing = byId.get(ao.order_id)
      if (existing) {
        const existingState = String(existing.state || '').toUpperCase()
        const nextState =
          existingState === 'CANCELLED' || existingState === 'FAILED'
            ? existing.state
            : ao.state || existing.state
        byId.set(ao.order_id, {
          ...existing,
          state: nextState,
          order_type: ao.order_type || existing.order_type,
          items: ao.items && Object.keys(ao.items).length > 0 ? ao.items : existing.items,
          batch_id: ao.batch_id ?? existing.batch_id ?? null,
          box_id: ao.box_id ?? existing.box_id ?? null,
          created_at: existing.created_at || Number(ao.created_at || 0),
        })
      } else {
        byId.set(ao.order_id, {
          order_id: ao.order_id,
          items: ao.items || {},
          order_type: ao.order_type || 'standard',
          total_paise: Number(ao.total_paise ?? 0),
          state: ao.state || 'PENDING',
          customer_status: ao.customer_status,
          batch_id: ao.batch_id ?? null,
          box_id: ao.box_id ?? null,
          created_at: Number(ao.created_at || Date.now()),
        })
      }
    }
  }

  const merged: MergedOrderView[] = Array.from(byId.values()).map((o) => {
    const promotedState =
      deliveredOrderIds.has(o.order_id) && String(o.state || '').toUpperCase() !== 'COMPLETED'
        ? 'COMPLETED'
        : o.state
    const stateUpper = String(promotedState || '').toUpperCase()

    const simBx = simBoxByOrder.get(o.order_id) || (o.box_id ? simBoxById.get(o.box_id) : undefined)
    const obsBx = simBx ? obsBoxById.get(simBx.id) : o.box_id ? obsBoxById.get(o.box_id) : undefined
    const activeBx = obsBx || simBx

    const totalBalls = Math.max(
      1,
      Object.values(o.items || {}).reduce((acc, v) => acc + Number(v || 0), 0),
    )

    const plannedLines =
      releasedLinesByOrder.get(o.order_id) ||
      plannedByOrder[o.order_id] ||
      []

    const nodeLine = extractLineFromNodeOrEdge(activeBx?.current_node, simBx?.current_edge)
    const eventLine = latestLineEventByOrder.get(o.order_id) ?? null
    const assignedLine = nodeLine ?? eventLine ?? (plannedLines[0] ?? null)

    const filledBalls =
      stateUpper === 'COMPLETED'
        ? totalBalls
        : Math.max(0, Math.min(totalBalls, Number(activeBx?.fill_count ?? 0)))
    const progressPct =
      stateUpper === 'COMPLETED'
        ? 100
        : Math.min(100, Math.round((filledBalls / totalBalls) * 100))

    return {
      ...o,
      state: promotedState,
      total_paise: Number(o.total_paise ?? 0),
      box_id: activeBx?.id || o.box_id || null,
      assignedLine,
      plannedLines,
      filledBalls,
      totalBalls,
      progressPct,
      isLineFaulted: stateUpper !== 'COMPLETED' && isLineFaultedInTwin(twinState, assignedLine),
    }
  })

  merged.sort((a, b) => {
    const diff = Number(b.created_at || 0) - Number(a.created_at || 0)
    if (diff !== 0) return diff
    return String(b.order_id).localeCompare(String(a.order_id))
  })

  return merged
}
