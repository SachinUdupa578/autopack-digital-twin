import fs from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import {
  alignTimestampSec,
  buildCompareHistory,
  buildCompareSignalSeries,
  buildDrilldownHistory,
  buildMetricSeries,
  buildThresholdGradientStops,
  computeSystemTemperatureSummary,
  computeThresholdYDomain,
  DEFAULT_CRITICAL_RED,
  DEFAULT_NORMAL_BLUE,
  DEFAULT_WARNING_ORANGE,
  evaluateThresholdBand,
  getThresholdDirection,
  mergeCompareHistoryWithLive,
  mergeComparePoint,
  mergeDrilldownHistoryWithLive,
  mergeDrilldownPoint,
} from './telemetrySeries'

describe('telemetrySeries continuity & alignment', () => {
  it('filters staggered multi-metric history into gap-free time-sorted numeric series', () => {
    const historyRows = [
      { ts: 1002.1, signal: 'temperature_c', value: 25.4 },
      { ts: 1000.1, signal: 'temperature_c', value: '25.0' },
      { ts: 1001.1, signal: 'temperature_c', value: null },
      { ts: 1001.2, signal: 'vibration_mms', value: 0.42 },
      { ts: 1003.1, signal: 'temperature_c', value: Number.NaN },
      { ts: 1004.1, signal: 'temperature_c', value: 25.8 },
    ]

    const drilldown = buildDrilldownHistory(historyRows)
    const tempSeries = buildMetricSeries(drilldown, 'temperature_c')

    expect(tempSeries).toHaveLength(3)
    expect(tempSeries.map(p => p.ts)).toEqual([1000, 1002, 1004])
    expect(tempSeries.map(p => p.value)).toEqual([25.0, 25.4, 25.8])
    expect(tempSeries.every(p => typeof p.value === 'number' && Number.isFinite(p.value))).toBe(true)

    // Vibration-only bucket at 1001.0 never injects a null gap into temperature_c
    const vibSeries = buildMetricSeries(drilldown, 'vibration_mms')
    expect(vibSeries).toHaveLength(1)
    expect(vibSeries[0].value).toBe(0.42)
  })

  it('merges live points without clobbering existing fields or dropping points during history load', () => {
    let pts = mergeDrilldownPoint([], { ts: 1005.0, temperature_c: 26.1, conveyor_speed: 50.0 }, 900)
    // Subsequent WS frame only provides temperature_c (conveyor_speed is null)
    pts = mergeDrilldownPoint(pts, { ts: 1005.1, temperature_c: 26.3, conveyor_speed: null }, 900)
    expect(pts).toHaveLength(1)
    expect(pts[0].temperature_c).toBe(26.3)
    expect(pts[0].conveyor_speed).toBe(50.0)

    // Newly started asset gets a connected 2-point series as soon as 2 buckets exist
    pts = mergeDrilldownPoint(pts, { ts: 1005.6, temperature_c: 26.5 }, 900)
    const tempSeries = buildMetricSeries(pts, 'temperature_c')
    expect(tempSeries.length).toBeGreaterThanOrEqual(2)
    expect(tempSeries.map(p => p.ts)).toEqual([1005, 1005.5])

    // Resolving /history keeps live points newer than history
    const merged = mergeDrilldownHistoryWithLive(
      [{ ts: 1000.0, signal: 'temperature_c', value: 25.0 }],
      pts,
      900,
    )
    expect(buildMetricSeries(merged, 'temperature_c').map(p => p.ts)).toEqual([1000, 1005, 1005.5])
  })

  it('aligns staggered multi-line timestamps into 500ms buckets cleanly', () => {
    expect(alignTimestampSec(1796953646.816, 500)).toBe(1796953647)
    expect(alignTimestampSec(1796953646.39, 500)).toBe(1796953646.5)

    const cmp = buildCompareHistory([
      {
        lineKey: 'l1',
        rows: [
          { ts: 1000.12, signal: 'temperature_c', value: 25.1 },
          { ts: 1001.15, signal: 'temperature_c', value: 25.3 },
        ],
      },
      {
        lineKey: 'l2',
        rows: [
          { ts: 1000.24, signal: 'temperature_c', value: 25.2 },
          { ts: 1001.62, signal: 'temperature_c', value: 25.4 },
        ],
      },
      {
        lineKey: 'l3',
        rows: [
          { ts: 1000.18, signal: 'temperature_c', value: 24.9 },
          { ts: 1001.11, signal: 'temperature_c', value: 25.0 },
        ],
      },
    ])

    // 1000.12, 1000.24, 1000.18 all align to 1000.0
    const tempCompare = buildCompareSignalSeries(cmp, 'temperature_c')
    expect(tempCompare[0]).toMatchObject({ ts: 1000, l1: 25.1, l2: 25.2, l3: 24.9 })
    expect(tempCompare.map(p => p.ts)).toEqual([1000, 1001, 1001.5])

    // Live updates merge cleanly without losing history
    const withLive = mergeComparePoint(
      cmp,
      { ts: 1002.1, l1_temperature_c: 25.5, l2_temperature_c: 25.5, l3_temperature_c: 25.1 },
      900,
    )
    const merged = mergeCompareHistoryWithLive(
      [{ lineKey: 'l1', rows: [{ ts: 999.0, signal: 'temperature_c', value: 24.8 }] }],
      withLive,
      900,
    )
    expect(buildCompareSignalSeries(merged, 'temperature_c').map(p => p.ts)).toEqual([
      999, 1000, 1001, 1001.5, 1002,
    ])
  })
})

describe('computeSystemTemperatureSummary', () => {
  it('keeps combined system mean temperature bounded in 20-30C when all lines and shared assets idle normally', () => {
    const assets: Record<string, any> = {
      L1_PRODUCT_CONVEYOR: { signals: { temperature_c: { value: 25.1 } } },
      L2_PRODUCT_CONVEYOR: { signals: { temperature_c: { value: 25.0 } } },
      L3_PRODUCT_CONVEYOR: { signals: { temperature_c: { value: 24.9 } } },
      MAIN_BOX_CONVEYOR: { signals: { temperature_c: { value: 25.2 } } },
      L1_P1_FEED: { signals: { temperature_c: { value: 25.0 } } },
    }

    const summary = computeSystemTemperatureSummary(assets)
    expect(summary.meanTempC).toBeCloseTo(25.04, 2)
    expect(summary.minTempC).toBe(24.9)
    expect(summary.maxTempC).toBe(25.2)
    expect(summary.hottestAssetId).toBe('MAIN_BOX_CONVEYOR')
    expect(summary.meanTempC!).toBeGreaterThanOrEqual(summary.minTempC!)
    expect(summary.meanTempC!).toBeLessThanOrEqual(summary.maxTempC!)
    expect(summary.meanTempC!).toBeGreaterThanOrEqual(20)
    expect(summary.meanTempC!).toBeLessThanOrEqual(30)
  })

  it('reflects localized heating accurately while remaining bounded between min and max asset temperatures', () => {
    const assets: Record<string, any> = {
      L1_PRODUCT_CONVEYOR: { signals: { temperature_c: { value: 85.0 } } },
      L2_PRODUCT_CONVEYOR: { signals: { temperature_c: { value: 25.0 } } },
      L3_PRODUCT_CONVEYOR: { signals: { temperature_c: { value: 25.0 } } },
      MAIN_BOX_CONVEYOR: { signals: { temperature_c: { value: 25.0 } } },
    }

    const summary = computeSystemTemperatureSummary(assets)
    expect(summary.meanTempC).toBe(40.0)
    expect(summary.minTempC).toBe(25.0)
    expect(summary.maxTempC).toBe(85.0)
    expect(summary.hottestAssetId).toBe('L1_PRODUCT_CONVEYOR')
    expect(summary.meanTempC!).toBeGreaterThanOrEqual(summary.minTempC!)
    expect(summary.meanTempC!).toBeLessThanOrEqual(summary.maxTempC!)
  })
})

describe('smooth threshold gradients & dot-free charts', () => {
  it('computes upper-threshold gradient stops (Blue -> Orange -> Red) for temperature/vibration/current', () => {
    expect(getThresholdDirection('temperature_c')).toBe('upper')
    expect(getThresholdDirection('vibration_mms')).toBe('upper')
    expect(getThresholdDirection('current_amps')).toBe('upper')

    // Range 25..100 with warn=65, crit=95
    const grad = buildThresholdGradientStops(25, 100, 65, 95, 'upper', DEFAULT_NORMAL_BLUE)
    expect(grad.isUniform).toBe(false)
    expect(grad.stops[0].color).toBe(DEFAULT_CRITICAL_RED)
    expect(grad.stops[grad.stops.length - 1].color).toBe(DEFAULT_NORMAL_BLUE)
    expect(grad.stops.some(s => s.color === DEFAULT_WARNING_ORANGE)).toBe(true)

    // Flat line at normal temp stays solid Blue
    const flatNormal = buildThresholdGradientStops(25, 25, 65, 95, 'upper', DEFAULT_NORMAL_BLUE)
    expect(flatNormal.isUniform).toBe(true)
    expect(flatNormal.solidColor).toBe(DEFAULT_NORMAL_BLUE)
  })

  it('computes lower-threshold gradient stops & band checks for hopper_fill_pct (Blue > Warn > Crit)', () => {
    expect(getThresholdDirection('hopper_fill_pct')).toBe('lower')

    // 100% full hopper is NORMAL (never flagged warn/crit!)
    expect(evaluateThresholdBand(100, 20, 10, 'lower')).toEqual({ isWarn: false, isCrit: false })
    expect(evaluateThresholdBand(15, 20, 10, 'lower')).toEqual({ isWarn: true, isCrit: false })
    expect(evaluateThresholdBand(6, 20, 10, 'lower')).toEqual({ isWarn: false, isCrit: true })

    // Depletion from 100% down to 5% with warn=20, crit=10 -> Blue at top, Orange middle, Red bottom
    const grad = buildThresholdGradientStops(5, 100, 20, 10, 'lower', DEFAULT_NORMAL_BLUE)
    expect(grad.isUniform).toBe(false)
    expect(grad.stops[0].color).toBe(DEFAULT_NORMAL_BLUE)
    expect(grad.stops.some(s => s.color === DEFAULT_WARNING_ORANGE)).toBe(true)
    expect(grad.stops[grad.stops.length - 1].color).toBe(DEFAULT_CRITICAL_RED)

    // Y-domain clamps hopper fill <= 100 and includes thresholds when depleting
    const [yMin, yMax] = computeThresholdYDomain([100, 45, 18], 20, 10, {
      direction: 'lower',
      minPad: 2,
      maxCap: 100,
    })
    expect(Number(yMin)).toBeLessThanOrEqual(10)
    expect(Number(yMax)).toBeLessThanOrEqual(100)

    // Hopper history merges into gap-free sorted numeric points
    const hist = buildDrilldownHistory([
      { ts: 1002.1, signal: 'hopper_fill_pct', value: 85.0 },
      { ts: 1000.1, signal: 'hopper_fill_pct', value: 100.0 },
      { ts: 1001.1, signal: 'hopper_fill_pct', value: null },
      { ts: 1004.1, signal: 'hopper_fill_pct', value: 15.0 },
    ])
    const hopSeries = buildMetricSeries(hist, 'hopper_fill_pct')
    expect(hopSeries.map(p => p.value)).toEqual([100, 85, 15])
  })

  it('enforces dot={false} with zero beaded renderThresholdDot markers in MachineHealth.tsx', () => {
    const src = fs.readFileSync(path.resolve(__dirname, 'MachineHealth.tsx'), 'utf-8')
    expect(src).not.toContain('renderThresholdDot')
    expect(src).toContain('dot={false}')
    expect(src).toContain('connectNulls={true}')
    expect(src).toContain('isAnimationActive={false}')
    expect(src).toContain('type="monotone"')
  })
})
