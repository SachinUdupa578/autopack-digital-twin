export interface OrderRecord {
  order_id: string
  items: Record<string, number>
  order_type: string
  state: string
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

export type ExecutionFeedKind = 'assignment' | 'line_switch' | 'fault' | 'completed'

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
    const matchL = s.match(/L([123])\b/i) || s.match(/br([123])/i) || s.match(/LINE_([123])/i)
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

  const simBoxes: any[] = Array.isArray(simState?.boxes) ? simState.boxes : []
  const obsBoxes: any[] = Array.isArray(twinState?.observed_boxes) ? twinState.observed_boxes : []
  const obsBoxById = new Map<string, any>(obsBoxes.map((b) => [b.id, b]))
  const simBoxByOrder = new Map<string, any>()
  const simBoxById = new Map<string, any>()
  for (const bx of simBoxes) {
    simBoxById.set(bx.id, bx)
    if (bx.order_id) simBoxByOrder.set(bx.order_id, bx)
  }

  const plannedByOrder = extractPlannedLinesByOrder(agentsLive)

  // Map recent sim events by order for line clues
  const latestLineEventByOrder = new Map<string, number>()
  const releasedLinesByOrder = new Map<string, number[]>()
  const sortedEvents = [...(simEvents || [])].sort(
    (a, b) => Number(a.sim_tick_us || 0) - Number(b.sim_tick_us || 0),
  )

  const newFeedEvents: ExecutionFeedEvent[] = []
  const pushUniqueEvent = (ev: ExecutionFeedEvent) => {
    if (tracker.seenKeys.has(ev.id)) return
    tracker.seenKeys.add(ev.id)
    newFeedEvents.push(ev)
  }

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
    } else if (etype === 'ASSET_PROTECTED_STOP') {
      const entity = String(ev?.entity || '')
      const ln = extractLineFromNodeOrEdge(entity, null)
      const key = `prot:${ev?.sim_tick_us || ''}:${entity}`
      const reason = ev?.payload?.protection_reason || 'Protective stop triggered'
      pushUniqueEvent({
        id: key,
        timestampMs: nowMs,
        kind: 'fault',
        orderId: oid || entity,
        fromLine: ln,
        reason,
        text: `${ln ? `Line ${ln}` : entity} faulted: ${reason}`,
      })
    } else if (etype === 'DELIVERY_CONFIRMED' && oid) {
      const key = `deliv:${oid}`
      const qty = ev?.payload?.delivered_ball_count
      pushUniqueEvent({
        id: key,
        timestampMs: nowMs,
        kind: 'completed',
        orderId: oid,
        text: `Order ${shortOrderLabel(oid)} delivered (${qty ?? 'all'} balls)${ev?.box_id ? ` via ${ev.box_id}` : ''}`,
      })
    }
  }

  const activeRaw = (orders || []).filter(
    (o) => o.state !== 'COMPLETED' && o.state !== 'CANCELLED',
  )

  const activeOrders: ExecutionOrderView[] = activeRaw.map((o) => {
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
          text: `Order ${shortId} assigned to Line ${assignedLine}${
            activeBx?.id ? ` (${activeBx.id} · ${totalBalls} balls)` : ` (${totalBalls} balls)`
          }`,
        })
      } else if (prevTrack.currentLine !== assignedLine) {
        const fromLine = prevTrack.currentLine
        const faulted = isLineFaultedInTwin(twinState, fromLine)
        const reason = faulted ? `Line ${fromLine} fault` : 'Line reroute / multi-line'
        prevTrack.currentLine = assignedLine
        pushUniqueEvent({
          id: `switch:${o.order_id}:L${fromLine}->L${assignedLine}:${tracker.seenKeys.size}`,
          timestampMs: nowMs,
          kind: 'line_switch',
          orderId: o.order_id,
          fromLine,
          toLine: assignedLine,
          reason,
          text: `Order ${shortId} switched Line ${fromLine} -> Line ${assignedLine} (${reason})`,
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
