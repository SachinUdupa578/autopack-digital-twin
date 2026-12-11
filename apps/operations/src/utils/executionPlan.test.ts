import { describe, expect, it } from 'vitest'
import {
  buildLiveExecutionSnapshot,
  createExecutionTrackerState,
  deriveDualModelViewState,
  extractLineFromNodeOrEdge,
  mergeOrdersWithLiveState,
} from './executionPlan'
import {
  BOX_TRANSFER_CUE_COOLDOWN_MS,
  computeMotorHumTarget,
  DISPENSE_CUE_COOLDOWN_MS,
} from './soundEngine'

describe('executionPlan', () => {
  it('extracts production line numbers from node, edge, and asset identifiers', () => {
    expect(extractLineFromNodeOrEdge('fill-L1', null)).toBe(1)
    expect(extractLineFromNodeOrEdge('jct-branch-L2', null)).toBe(2)
    expect(extractLineFromNodeOrEdge('L2_PRODUCT_CONVEYOR', null)).toBe(2)
    expect(extractLineFromNodeOrEdge(null, 'e-br3-enter')).toBe(3)
    expect(extractLineFromNodeOrEdge('node-storage', 'e-main-1')).toBeNull()
  })

  it('tracks initial assignments and mid-order line shifts with fault reasons', () => {
    const tracker = createExecutionTrackerState()
    const baseOrder = {
      order_id: 'ord-104',
      items: { P1: 10, P2: 10 },
      order_type: 'standard',
      state: 'IN_PRODUCTION',
      box_id: 'BOX-01',
      created_at: 1000,
    }

    // Initial hydration seeds tracker
    const snap1 = buildLiveExecutionSnapshot({
      orders: [baseOrder],
      simState: {
        boxes: [{ id: 'BOX-01', state: 'FILLING', order_id: 'ord-104', current_node: 'fill-L2', fill_count: 5 }],
      },
      twinState: {
        lines: { '1': { status: 'OPERATIONAL', condition: 'HEALTHY' }, '2': { status: 'OPERATIONAL', condition: 'HEALTHY' } },
        observed_boxes: [{ id: 'BOX-01', state: 'FILLING', current_node: 'fill-L2', fill_count: 5 }],
      },
      agentsLive: null,
      simEvents: [],
      tracker,
      nowMs: 1000,
    })

    expect(snap1.activeOrders).toHaveLength(1)
    expect(snap1.activeOrders[0].assignedLine).toBe(2)
    expect(snap1.activeOrders[0].progressPct).toBe(25)
    expect(snap1.newFeedEvents[0].kind).toBe('assignment')
    expect(snap1.newFeedEvents[0].text).toContain('Order #104 assigned -> Line 2')

    // Mid-order line switch from Line 2 -> Line 1 when Line 2 is faulted
    const snap2 = buildLiveExecutionSnapshot({
      orders: [baseOrder],
      simState: {
        boxes: [{ id: 'BOX-01', state: 'IN_TRANSIT', order_id: 'ord-104', current_node: 'fill-L1', fill_count: 10 }],
      },
      twinState: {
        lines: {
          '1': { status: 'OPERATIONAL', condition: 'HEALTHY' },
          '2': { status: 'FAULTED', condition: 'TRIPPED' },
        },
        observed_boxes: [{ id: 'BOX-01', state: 'IN_TRANSIT', current_node: 'fill-L1', fill_count: 10 }],
      },
      agentsLive: null,
      simEvents: [],
      tracker,
      nowMs: 2000,
    })

    expect(snap2.activeOrders[0].assignedLine).toBe(1)
    expect(snap2.activeOrders[0].progressPct).toBe(50)
    expect(snap2.newFeedEvents).toHaveLength(1)
    expect(snap2.newFeedEvents[0].kind).toBe('line_switch')
    expect(snap2.newFeedEvents[0].text).toContain('Order #104 shifted Line 2 -> Line 1 (Line 2 fault handoff)')
  })

  it('excludes non-execution order log events and queued orders from the Home execution feed', () => {
    const tracker = createExecutionTrackerState()
    const snap = buildLiveExecutionSnapshot({
      orders: [
        {
          order_id: 'ord-queued-1',
          items: { P1: 4 },
          order_type: 'standard',
          state: 'QUEUED',
          created_at: 1000,
        },
        {
          order_id: 'ord-pending-2',
          items: { P2: 6 },
          order_type: 'rush',
          state: 'ACCEPTED',
          created_at: 1100,
        },
        {
          order_id: 'ord-done-3',
          items: { P3: 5 },
          order_type: 'standard',
          state: 'COMPLETED',
          created_at: 900,
        },
      ],
      simState: { boxes: [] },
      twinState: { lines: {}, observed_boxes: [] },
      agentsLive: null,
      simEvents: [
        { event_type: 'ORDER_CREATED', order_id: 'ord-queued-1', timestamp_us: 100 },
        { event_type: 'ORDER_SUBMITTED', order_id: 'ord-pending-2', timestamp_us: 110 },
        { event_type: 'ORDER_LOGGED', order_id: 'ord-pending-2', timestamp_us: 120 },
        { event_type: 'ORDER_QUEUED', order_id: 'ord-queued-1', timestamp_us: 130 },
        { event_type: 'DELIVERY_CONFIRMED', order_id: 'ord-done-3', timestamp_us: 140, payload: { delivered_ball_count: 5 } },
        {
          event_type: 'ASSET_PROTECTED_STOP',
          entity: 'L2_PRODUCT_CONVEYOR',
          timestamp_us: 150,
          payload: { protection_reason: 'Thermal trip' },
        },
      ],
      tracker,
      nowMs: 3000,
    })

    expect(snap.activeOrders).toHaveLength(0)
    expect(snap.newFeedEvents).toHaveLength(1)
    expect(snap.newFeedEvents[0].kind).toBe('fault')
    expect(snap.newFeedEvents[0].text).toContain('Line 2 fault handoff: Thermal trip')
  })

  it('merges live /ws/state active_orders with GET /orders and observed box progress', () => {
    const merged = mergeOrdersWithLiveState({
      fetchedOrders: [
        {
          order_id: 'ord-existing',
          items: { P1: 10 },
          order_type: 'standard',
          total_paise: 5000,
          state: 'ACCEPTED',
          created_at: 1000,
        },
      ],
      wsActiveOrders: [
        {
          order_id: 'ord-existing',
          items: { P1: 10 },
          order_type: 'standard',
          state: 'IN_PRODUCTION',
          box_id: 'BOX-02',
          created_at: 1000,
        },
        {
          order_id: 'scen-rush-1',
          items: { P2: 8 },
          order_type: 'rush',
          state: 'IN_PRODUCTION',
          box_id: 'BOX-03',
          created_at: 2000,
        },
      ],
      deliveries: [],
      simState: {
        boxes: [
          { id: 'BOX-02', state: 'FILLING', order_id: 'ord-existing', current_node: 'fill-L1', fill_count: 4 },
          { id: 'BOX-03', state: 'FILLING', order_id: 'scen-rush-1', current_node: 'fill-L3', fill_count: 6 },
        ],
      },
      twinState: {
        observed_boxes: [
          { id: 'BOX-02', state: 'FILLING', current_node: 'fill-L1', fill_count: 5 },
          { id: 'BOX-03', state: 'FILLING', current_node: 'fill-L3', fill_count: 6 },
        ],
      },
      agentsLive: null,
      simEvents: [],
    })

    expect(merged).toHaveLength(2)
    expect(merged[0].order_id).toBe('scen-rush-1')
    expect(merged[0].assignedLine).toBe(3)
    expect(merged[0].progressPct).toBe(75)

    expect(merged[1].order_id).toBe('ord-existing')
    expect(merged[1].state).toBe('IN_PRODUCTION')
    expect(merged[1].box_id).toBe('BOX-02')
    expect(merged[1].assignedLine).toBe(1)
    expect(merged[1].filledBalls).toBe(5)
    expect(merged[1].progressPct).toBe(50)
  })
})

describe('soundEngine', () => {
  it('scales industrial motor hum and roller rumble in audible range with belt speed and drops to 0 when idle, paused, or muted', () => {
    const stopped = computeMotorHumTarget(false, 60, false)
    expect(stopped.gain).toBe(0)
    expect(stopped.beltRumbleGain).toBe(0)

    expect(computeMotorHumTarget(true, 0, false).gain).toBe(0)
    expect(computeMotorHumTarget(true, 60, true).gain).toBe(0)

    const slow = computeMotorHumTarget(true, 30, false)
    const fast = computeMotorHumTarget(true, 100, false)
    expect(slow.gain).toBeGreaterThanOrEqual(0.10)
    expect(fast.gain).toBeLessThanOrEqual(0.18)
    expect(fast.gain).toBeGreaterThan(slow.gain)
    expect(slow.beltRumbleGain).toBeGreaterThan(0)
    expect(fast.frequencyHz).toBeGreaterThan(slow.frequencyHz)
    expect(slow.frequencyHz).toBeGreaterThanOrEqual(145)
    expect(fast.frequencyHz).toBeLessThanOrEqual(170)
    expect(slow.harmonicHz).toBeGreaterThanOrEqual(220)
    expect(fast.harmonicHz).toBeLessThanOrEqual(250)
    expect(slow.thirdHarmonicHz).toBeGreaterThanOrEqual(330)
    expect(fast.thirdHarmonicHz).toBeLessThanOrEqual(375)
    expect(slow.beltRumbleHz).toBeGreaterThanOrEqual(260)
    expect(fast.beltRumbleHz).toBeLessThanOrEqual(550)
  })

  it('enforces >= 300ms cooldown on hopper dispense and box transfer cues to avoid rapid-fire pops', () => {
    expect(DISPENSE_CUE_COOLDOWN_MS).toBeGreaterThanOrEqual(300)
    expect(BOX_TRANSFER_CUE_COOLDOWN_MS).toBeGreaterThanOrEqual(300)
  })
})

describe('dual-model sequential gate view state', () => {
  it('separates Digital Twin and Production payloads cleanly across 1/2 Rule-Based -> 2/2 RL Agent -> Evaluation -> Production Winner -> IDLE', () => {
    const twinPayload = { observed_box_count: 1, observed_boxes: [{ id: 'BOX-01', state: 'FILLING' }] }
    const prodIdlePayload = { observed_box_count: 0, observed_boxes: [{ id: 'BOX-01', state: 'STORAGE' }] }
    const prodActivePayload = { observed_box_count: 2, observed_boxes: [{ id: 'BOX-01', state: 'FILLING' }, { id: 'BOX-02', state: 'FILLING' }] }

    // Stage 1 (Trial 1/2): Rule-Based Plan simulating on Digital Twin, Production holding
    const s1a = deriveDualModelViewState({
      digital_twin_state: twinPayload,
      production_state: prodIdlePayload,
      execution_pipeline: {
        stage: 'TWIN_SIMULATING',
        active_model: 'DIGITAL_TWIN',
        order_ids: ['ord-1'],
        active_candidate: 'RULE_BASED',
        candidate_index: 1,
        candidate_total: 2,
        candidate_progress_pct: 64,
        twin_progress_pct: 32,
        candidate_runs: [
          {
            agent: 'RULE_BASED',
            label: 'Rule-Based Agent',
            status: 'SIMULATING',
            projected_makespan_s: 12.4,
            score: 91.5,
            line_assignments: [{ order_id: 'ord-1', lines: [1, 2] }],
          },
          {
            agent: 'RL_AGENT',
            label: 'RL Agent',
            status: 'PENDING',
            projected_makespan_s: 10.8,
            score: 96.2,
            line_assignments: [{ order_id: 'ord-1', lines: [2, 3] }],
          },
        ],
        evaluation: null,
      },
    })
    expect(s1a.pipeline.stage).toBe('TWIN_SIMULATING')
    expect(s1a.pipeline.active_candidate).toBe('RULE_BASED')
    expect(s1a.pipeline.candidate_index).toBe(1)
    expect(s1a.twinBadgeText).toBe('SIMULATING 1/2 — RULE-BASED PLAN')
    expect(s1a.twinStatusTone).toBe('twin_active')
    expect(s1a.productionBadgeText).toBe('HOLDING — AWAITING TWIN & AGENT APPROVAL')
    expect(s1a.productionStatusTone).toBe('holding')
    expect(s1a.digitalTwinData).toBe(twinPayload)
    expect(s1a.productionData).toBe(prodIdlePayload)
    expect(s1a.activeAudioModelData).toBe(twinPayload)

    // Stage 1 (Trial 2/2): RL Agent Plan simulating on Digital Twin, Production still holding
    const s1b = deriveDualModelViewState({
      digital_twin_state: twinPayload,
      production_state: prodIdlePayload,
      execution_pipeline: {
        stage: 'TWIN_SIMULATING',
        active_model: 'DIGITAL_TWIN',
        order_ids: ['ord-1'],
        active_candidate: 'RL_AGENT',
        candidate_index: 2,
        candidate_total: 2,
        candidate_progress_pct: 50,
        twin_progress_pct: 75,
        candidate_runs: [
          {
            agent: 'RULE_BASED',
            label: 'Rule-Based Agent',
            status: 'COMPLETED',
            projected_makespan_s: 12.4,
            score: 91.5,
          },
          {
            agent: 'RL_AGENT',
            label: 'RL Agent',
            status: 'SIMULATING',
            projected_makespan_s: 10.8,
            score: 96.2,
          },
        ],
        evaluation: null,
      },
    })
    expect(s1b.pipeline.active_candidate).toBe('RL_AGENT')
    expect(s1b.pipeline.candidate_index).toBe(2)
    expect(s1b.twinBadgeText).toBe('SIMULATING 2/2 — RL AGENT PLAN')
    expect(s1b.productionBadgeText).toBe('HOLDING — AWAITING TWIN & AGENT APPROVAL')

    // Stage 2: Main Agent evaluating both trials, Twin standby, Production holding
    const s2 = deriveDualModelViewState({
      digital_twin_state: prodIdlePayload,
      production_state: prodIdlePayload,
      execution_pipeline: {
        stage: 'AGENT_EVALUATING',
        active_model: 'NONE',
        order_ids: ['ord-1'],
        active_candidate: null,
        candidate_index: null,
        candidate_total: 2,
        candidate_progress_pct: 100,
        twin_progress_pct: 100,
        candidate_runs: [
          { agent: 'RULE_BASED', label: 'Rule-Based Agent', status: 'COMPLETED', score: 91.5 },
          { agent: 'RL_AGENT', label: 'RL Agent', status: 'COMPLETED', score: 96.2 },
        ],
        evaluation: {
          rl_score: 96.2,
          rule_based_score: 91.5,
          selected_agent: 'RL Agent',
          selected_plan_summary: 'RL Agent · 1 order(s) on L1',
        },
      },
    })
    expect(s2.twinBadgeText).toBe('VERIFIED — STANDBY')
    expect(s2.productionBadgeText).toBe('HOLDING — AWAITING TWIN & AGENT APPROVAL')
    expect(s2.pipeline.evaluation?.selected_agent).toBe('RL Agent')

    // Stage 3: Production executing winning RL plan, Twin strictly standby
    const s3 = deriveDualModelViewState({
      digital_twin_state: prodIdlePayload,
      production_state: prodActivePayload,
      execution_pipeline: {
        stage: 'PRODUCTION_EXECUTING',
        active_model: 'PRODUCTION',
        order_ids: ['ord-1', 'ord-2'],
        twin_progress_pct: 100,
        production_progress_pct: 55,
        evaluation: { selected_agent: 'RL Agent', rl_score: 96.2, rule_based_score: 91.5 },
      },
    })
    expect(s3.twinBadgeText).toBe('VERIFIED — STANDBY')
    expect(s3.twinStatusTone).toBe('standby')
    expect(s3.productionBadgeText).toBe('ACTIVE — EXECUTING RL AGENT PLAN')
    expect(s3.productionStatusTone).toBe('prod_active')
    expect(s3.digitalTwinData).toBe(prodIdlePayload)
    expect(s3.productionData).toBe(prodActivePayload)
    expect(s3.activeAudioModelData).toBe(prodActivePayload)

    // Stage 3 when Rule-Based wins
    const s3Rule = deriveDualModelViewState({
      digital_twin_state: prodIdlePayload,
      production_state: prodActivePayload,
      execution_pipeline: {
        stage: 'PRODUCTION_EXECUTING',
        active_model: 'PRODUCTION',
        order_ids: ['ord-1'],
        twin_progress_pct: 100,
        production_progress_pct: 30,
        evaluation: { selected_agent: 'Rule-Based Agent', rl_score: 88.0, rule_based_score: 94.0 },
      },
    })
    expect(s3Rule.productionBadgeText).toBe('ACTIVE — EXECUTING RULE-BASED PLAN')

    // IDLE
    const idle = deriveDualModelViewState({
      digital_twin_state: prodIdlePayload,
      production_state: prodIdlePayload,
      execution_pipeline: {
        stage: 'IDLE',
        active_model: 'NONE',
        order_ids: [],
        twin_progress_pct: 0,
        evaluation: null,
      },
    })
    expect(idle.twinBadgeText).toBe('IDLE')
    expect(idle.productionBadgeText).toBe('IDLE')
  })
})
