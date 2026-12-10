import { describe, expect, it } from 'vitest'
import {
  buildLiveExecutionSnapshot,
  createExecutionTrackerState,
  extractLineFromNodeOrEdge,
} from './executionPlan'
import { computeMotorHumTarget } from './soundEngine'

describe('executionPlan', () => {
  it('extracts production line numbers from node and edge identifiers', () => {
    expect(extractLineFromNodeOrEdge('fill-L1', null)).toBe(1)
    expect(extractLineFromNodeOrEdge('jct-branch-L2', null)).toBe(2)
    expect(extractLineFromNodeOrEdge(null, 'e-br3-enter')).toBe(3)
    expect(extractLineFromNodeOrEdge('node-storage', 'e-main-1')).toBeNull()
  })

  it('tracks initial assignments and mid-order line switches with fault reasons', () => {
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
    expect(snap2.newFeedEvents[0].text).toContain('Order #104 switched Line 2 -> Line 1 (Line 2 fault)')
  })
})

describe('soundEngine', () => {
  it('scales motor hum with belt speed and drops to 0 when idle, paused, or muted', () => {
    expect(computeMotorHumTarget(false, 60, false).gain).toBe(0)
    expect(computeMotorHumTarget(true, 0, false).gain).toBe(0)
    expect(computeMotorHumTarget(true, 60, true).gain).toBe(0)

    const slow = computeMotorHumTarget(true, 30, false)
    const fast = computeMotorHumTarget(true, 100, false)
    expect(slow.gain).toBeGreaterThan(0)
    expect(fast.gain).toBeGreaterThan(slow.gain)
    expect(fast.frequencyHz).toBeGreaterThan(slow.frequencyHz)
  })
})
