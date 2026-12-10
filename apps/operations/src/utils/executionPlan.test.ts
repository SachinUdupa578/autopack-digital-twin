import { describe, expect, it } from 'vitest'
import {
  buildLiveExecutionSnapshot,
  createExecutionTrackerState,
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
