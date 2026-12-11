export type MetricSignalKey =
  | 'vibration_mms'
  | 'temperature_c'
  | 'current_amps'
  | 'conveyor_speed'
  | 'hopper_fill_pct'
  | 'dispenser_rate'
  | 'optical_ball_count'

export type CompareSignalKey =
  | 'vibration_mms'
  | 'temperature_c'
  | 'current_amps'
  | 'conveyor_speed'

export interface ChartPoint {
  ts: number
  timeLabel: string
  vibration_mms: number | null
  temperature_c: number | null
  current_amps: number | null
  conveyor_speed: number | null
  hopper_fill_pct: number | null
  dispenser_rate: number | null
  optical_ball_count: number | null
}

export interface MetricPoint {
  ts: number
  timeLabel: string
  value: number
}

export interface CompareChartPoint {
  ts: number
  timeLabel: string
  l1_vibration_mms: number | null
  l2_vibration_mms: number | null
  l3_vibration_mms: number | null
  l1_temperature_c: number | null
  l2_temperature_c: number | null
  l3_temperature_c: number | null
  l1_current_amps: number | null
  l2_current_amps: number | null
  l3_current_amps: number | null
  l1_conveyor_speed: number | null
  l2_conveyor_speed: number | null
  l3_conveyor_speed: number | null
}

export interface CompareSignalPoint {
  ts: number
  timeLabel: string
  l1: number | null
  l2: number | null
  l3: number | null
}

export interface SystemTempSummary {
  meanTempC: number | null
  minTempC: number | null
  maxTempC: number | null
  hottestAssetId: string | null
  assetCount: number
  lineTemps: {
    l1: number | null
    l2: number | null
    l3: number | null
  }
}

export const DEFAULT_BUCKET_MS = 500

const DRILLDOWN_KEYS: MetricSignalKey[] = [
  'vibration_mms',
  'temperature_c',
  'current_amps',
  'conveyor_speed',
  'hopper_fill_pct',
  'dispenser_rate',
  'optical_ball_count',
]

const COMPARE_KEYS: Array<Exclude<keyof CompareChartPoint, 'ts' | 'timeLabel'>> = [
  'l1_vibration_mms',
  'l2_vibration_mms',
  'l3_vibration_mms',
  'l1_temperature_c',
  'l2_temperature_c',
  'l3_temperature_c',
  'l1_current_amps',
  'l2_current_amps',
  'l3_current_amps',
  'l1_conveyor_speed',
  'l2_conveyor_speed',
  'l3_conveyor_speed',
]

export function toFiniteNumber(val: unknown): number | null {
  if (val === null || val === undefined || typeof val === 'boolean' || val === '') {
    return null
  }
  const num = Number(val)
  return Number.isFinite(num) ? num : null
}

export function alignTimestampSec(tsSec: number, bucketMs: number = DEFAULT_BUCKET_MS): number {
  if (!Number.isFinite(tsSec)) return NaN
  const stepSec = Math.max(0.1, bucketMs / 1000)
  return Number((Math.round(tsSec / stepSec) * stepSec).toFixed(3))
}

export function formatTime(tsSec: number): string {
  if (!Number.isFinite(tsSec)) return '--:--:--'
  const d = new Date(tsSec * 1000)
  return d.toLocaleTimeString([], {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

export function createEmptyChartPoint(ts: number): ChartPoint {
  return {
    ts,
    timeLabel: formatTime(ts),
    vibration_mms: null,
    temperature_c: null,
    current_amps: null,
    conveyor_speed: null,
    hopper_fill_pct: null,
    dispenser_rate: null,
    optical_ball_count: null,
  }
}

export function createEmptyComparePoint(ts: number): CompareChartPoint {
  return {
    ts,
    timeLabel: formatTime(ts),
    l1_vibration_mms: null,
    l2_vibration_mms: null,
    l3_vibration_mms: null,
    l1_temperature_c: null,
    l2_temperature_c: null,
    l3_temperature_c: null,
    l1_current_amps: null,
    l2_current_amps: null,
    l3_current_amps: null,
    l1_conveyor_speed: null,
    l2_conveyor_speed: null,
    l3_conveyor_speed: null,
  }
}

function mergeChartPointFields(target: ChartPoint, source: Partial<ChartPoint>): ChartPoint {
  for (const key of DRILLDOWN_KEYS) {
    const v = toFiniteNumber(source[key])
    if (v !== null) {
      target[key] = v
    }
  }
  return target
}

function mergeComparePointFields(target: CompareChartPoint, source: Partial<CompareChartPoint>): CompareChartPoint {
  for (const key of COMPARE_KEYS) {
    const v = toFiniteNumber(source[key])
    if (v !== null) {
      target[key] = v
    }
  }
  return target
}

export function buildDrilldownHistory(
  rows: any[],
  bucketMs: number = DEFAULT_BUCKET_MS,
): ChartPoint[] {
  if (!Array.isArray(rows) || rows.length === 0) return []
  const byBucket = new Map<number, ChartPoint>()

  for (const r of rows) {
    const rawTs = toFiniteNumber(r?.ts)
    if (rawTs === null) continue
    const ts = alignTimestampSec(rawTs, bucketMs)
    if (!Number.isFinite(ts)) continue
    const val = toFiniteNumber(r?.value)
    if (val === null) continue

    let pt = byBucket.get(ts)
    if (!pt) {
      pt = createEmptyChartPoint(ts)
      byBucket.set(ts, pt)
    }

    const sig = String(r?.signal || '') as MetricSignalKey
    if (DRILLDOWN_KEYS.includes(sig)) {
      pt[sig] = val
    }
  }

  return Array.from(byBucket.values()).sort((a, b) => a.ts - b.ts)
}

export function mergeDrilldownPoint(
  prev: ChartPoint[],
  incoming: Partial<ChartPoint> & { ts: number },
  cutoffTs: number,
  bucketMs: number = DEFAULT_BUCKET_MS,
): ChartPoint[] {
  const alignedTs = alignTimestampSec(incoming.ts, bucketMs)
  if (!Number.isFinite(alignedTs)) return prev

  const byTs = new Map<number, ChartPoint>()
  for (const p of prev) {
    if (Number.isFinite(p.ts) && p.ts >= cutoffTs) {
      byTs.set(p.ts, { ...p })
    }
  }

  const existing = byTs.get(alignedTs) ?? createEmptyChartPoint(alignedTs)
  mergeChartPointFields(existing, incoming)
  byTs.set(alignedTs, existing)

  return Array.from(byTs.values()).sort((a, b) => a.ts - b.ts)
}

export function mergeDrilldownHistoryWithLive(
  historyRows: any[],
  existingPoints: ChartPoint[],
  cutoffTs: number,
  bucketMs: number = DEFAULT_BUCKET_MS,
): ChartPoint[] {
  const historyPts = buildDrilldownHistory(historyRows, bucketMs)
  const byTs = new Map<number, ChartPoint>()

  for (const p of historyPts) {
    if (p.ts >= cutoffTs) {
      byTs.set(p.ts, { ...p })
    }
  }
  for (const p of existingPoints) {
    if (!Number.isFinite(p.ts) || p.ts < cutoffTs) continue
    const alignedTs = alignTimestampSec(p.ts, bucketMs)
    const target = byTs.get(alignedTs) ?? createEmptyChartPoint(alignedTs)
    mergeChartPointFields(target, p)
    byTs.set(alignedTs, target)
  }

  return Array.from(byTs.values()).sort((a, b) => a.ts - b.ts)
}

export function buildMetricSeries(
  points: ChartPoint[],
  dataKey: MetricSignalKey,
): MetricPoint[] {
  const byTs = new Map<number, MetricPoint>()
  for (const p of points) {
    const ts = toFiniteNumber(p?.ts)
    const val = toFiniteNumber(p?.[dataKey])
    if (ts === null || val === null) continue
    byTs.set(ts, {
      ts,
      timeLabel: p.timeLabel || formatTime(ts),
      value: val,
    })
  }
  return Array.from(byTs.values()).sort((a, b) => a.ts - b.ts)
}

export function buildCompareHistory(
  lineHistories: Array<{ lineKey: 'l1' | 'l2' | 'l3'; rows: any[] }>,
  bucketMs: number = DEFAULT_BUCKET_MS,
): CompareChartPoint[] {
  const byBucket = new Map<number, CompareChartPoint>()

  for (const { lineKey, rows } of lineHistories) {
    if (!Array.isArray(rows)) continue
    for (const r of rows) {
      const rawTs = toFiniteNumber(r?.ts)
      if (rawTs === null) continue
      const ts = alignTimestampSec(rawTs, bucketMs)
      if (!Number.isFinite(ts)) continue
      const val = toFiniteNumber(r?.value)
      if (val === null) continue

      let pt = byBucket.get(ts)
      if (!pt) {
        pt = createEmptyComparePoint(ts)
        byBucket.set(ts, pt)
      }

      if (r.signal === 'vibration_mms') pt[`${lineKey}_vibration_mms`] = val
      else if (r.signal === 'temperature_c') pt[`${lineKey}_temperature_c`] = val
      else if (r.signal === 'current_amps') pt[`${lineKey}_current_amps`] = val
      else if (r.signal === 'conveyor_speed') pt[`${lineKey}_conveyor_speed`] = val
    }
  }

  return Array.from(byBucket.values()).sort((a, b) => a.ts - b.ts)
}

export function mergeComparePoint(
  prev: CompareChartPoint[],
  incoming: Partial<CompareChartPoint> & { ts: number },
  cutoffTs: number,
  bucketMs: number = DEFAULT_BUCKET_MS,
): CompareChartPoint[] {
  const alignedTs = alignTimestampSec(incoming.ts, bucketMs)
  if (!Number.isFinite(alignedTs)) return prev

  const byTs = new Map<number, CompareChartPoint>()
  for (const p of prev) {
    if (Number.isFinite(p.ts) && p.ts >= cutoffTs) {
      byTs.set(p.ts, { ...p })
    }
  }

  const existing = byTs.get(alignedTs) ?? createEmptyComparePoint(alignedTs)
  mergeComparePointFields(existing, incoming)
  byTs.set(alignedTs, existing)

  return Array.from(byTs.values()).sort((a, b) => a.ts - b.ts)
}

export function mergeCompareHistoryWithLive(
  lineHistories: Array<{ lineKey: 'l1' | 'l2' | 'l3'; rows: any[] }>,
  existingPoints: CompareChartPoint[],
  cutoffTs: number,
  bucketMs: number = DEFAULT_BUCKET_MS,
): CompareChartPoint[] {
  const historyPts = buildCompareHistory(lineHistories, bucketMs)
  const byTs = new Map<number, CompareChartPoint>()

  for (const p of historyPts) {
    if (p.ts >= cutoffTs) {
      byTs.set(p.ts, { ...p })
    }
  }
  for (const p of existingPoints) {
    if (!Number.isFinite(p.ts) || p.ts < cutoffTs) continue
    const alignedTs = alignTimestampSec(p.ts, bucketMs)
    const target = byTs.get(alignedTs) ?? createEmptyComparePoint(alignedTs)
    mergeComparePointFields(target, p)
    byTs.set(alignedTs, target)
  }

  return Array.from(byTs.values()).sort((a, b) => a.ts - b.ts)
}

export function buildCompareSignalSeries(
  points: CompareChartPoint[],
  signalKey: CompareSignalKey,
): CompareSignalPoint[] {
  const k1 = `l1_${signalKey}` as keyof CompareChartPoint
  const k2 = `l2_${signalKey}` as keyof CompareChartPoint
  const k3 = `l3_${signalKey}` as keyof CompareChartPoint

  const byTs = new Map<number, CompareSignalPoint>()
  for (const p of points) {
    const ts = toFiniteNumber(p?.ts)
    if (ts === null) continue
    const l1 = toFiniteNumber(p?.[k1])
    const l2 = toFiniteNumber(p?.[k2])
    const l3 = toFiniteNumber(p?.[k3])
    if (l1 === null && l2 === null && l3 === null) continue

    byTs.set(ts, {
      ts,
      timeLabel: p.timeLabel || formatTime(ts),
      l1,
      l2,
      l3,
    })
  }

  return Array.from(byTs.values()).sort((a, b) => a.ts - b.ts)
}

export function computeSystemTemperatureSummary(
  assets: Record<string, any> | undefined | null,
  fleetHealth?: any,
): SystemTempSummary {
  const temps: Array<{ aid: string; temp: number }> = []
  if (assets && typeof assets === 'object') {
    for (const [aid, adata] of Object.entries(assets)) {
      const rawTemp = adata?.signals?.temperature_c?.value ?? adata?.temperature_c
      const temp = toFiniteNumber(rawTemp)
      if (temp !== null) {
        temps.push({ aid, temp })
      }
    }
  }

  const l1 = toFiniteNumber(
    assets?.L1_PRODUCT_CONVEYOR?.signals?.temperature_c?.value ??
      assets?.L1_PRODUCT_CONVEYOR?.temperature_c,
  )
  const l2 = toFiniteNumber(
    assets?.L2_PRODUCT_CONVEYOR?.signals?.temperature_c?.value ??
      assets?.L2_PRODUCT_CONVEYOR?.temperature_c,
  )
  const l3 = toFiniteNumber(
    assets?.L3_PRODUCT_CONVEYOR?.signals?.temperature_c?.value ??
      assets?.L3_PRODUCT_CONVEYOR?.temperature_c,
  )

  if (temps.length > 0) {
    let minVal = temps[0].temp
    let maxVal = temps[0].temp
    let hottest = temps[0].aid
    let sum = 0
    for (const entry of temps) {
      sum += entry.temp
      if (entry.temp < minVal) minVal = entry.temp
      if (entry.temp > maxVal) {
        maxVal = entry.temp
        hottest = entry.aid
      }
    }
    const minRounded = Number(minVal.toFixed(2))
    const maxRounded = Number(maxVal.toFixed(2))
    const rawMeanRounded = Number((sum / temps.length).toFixed(2))
    const meanRounded = Math.min(maxRounded, Math.max(minRounded, rawMeanRounded))

    return {
      meanTempC: meanRounded,
      minTempC: minRounded,
      maxTempC: maxRounded,
      hottestAssetId: hottest,
      assetCount: temps.length,
      lineTemps: { l1, l2, l3 },
    }
  }

  const fhMean = toFiniteNumber(fleetHealth?.mean_temperature_c)
  const fhMin = toFiniteNumber(fleetHealth?.min_temperature_c)
  const fhMax = toFiniteNumber(fleetHealth?.max_temperature_c)

  return {
    meanTempC: fhMean,
    minTempC: fhMin,
    maxTempC: fhMax,
    hottestAssetId: fleetHealth?.hottest_asset_id ?? null,
    assetCount: 0,
    lineTemps: { l1, l2, l3 },
  }
}

export type ThresholdDirection = 'upper' | 'lower'

export interface GradientStop {
  offset: string
  color: string
}

export const DEFAULT_NORMAL_BLUE = '#3B82F6'
export const DEFAULT_WARNING_ORANGE = '#F97316'
export const DEFAULT_CRITICAL_RED = '#EF4444'

export function getThresholdDirection(
  signalKey: MetricSignalKey | CompareSignalKey,
): ThresholdDirection {
  return signalKey === 'hopper_fill_pct' ? 'lower' : 'upper'
}

export function evaluateThresholdBand(
  val: number | null,
  warnThr?: number,
  critThr?: number,
  direction: ThresholdDirection = 'upper',
): { isWarn: boolean; isCrit: boolean } {
  if (val === null || !Number.isFinite(val)) {
    return { isWarn: false, isCrit: false }
  }
  if (direction === 'lower') {
    const isCrit = typeof critThr === 'number' && val <= critThr
    const isWarn = !isCrit && typeof warnThr === 'number' && val <= warnThr
    return { isWarn, isCrit }
  }
  const isCrit = typeof critThr === 'number' && val >= critThr
  const isWarn = !isCrit && typeof warnThr === 'number' && val >= warnThr
  return { isWarn, isCrit }
}

export function getThresholdColor(
  val: number,
  warnThr?: number,
  critThr?: number,
  direction: ThresholdDirection = 'upper',
  normalColor: string = DEFAULT_NORMAL_BLUE,
): string {
  const { isWarn, isCrit } = evaluateThresholdBand(val, warnThr, critThr, direction)
  if (isCrit) return DEFAULT_CRITICAL_RED
  if (isWarn) return DEFAULT_WARNING_ORANGE
  return normalColor
}

export function computeThresholdYDomain(
  values: number[],
  warnThr?: number,
  critThr?: number,
  options?: {
    forceZeroMin?: boolean
    minPad?: number
    direction?: ThresholdDirection
    maxCap?: number
  },
): [number | 'auto', number | 'auto'] {
  const forceZeroMin = options?.forceZeroMin ?? false
  const minPad = options?.minPad ?? 0.5
  const direction = options?.direction ?? 'upper'
  const maxCap = options?.maxCap

  if (values.length === 0) {
    return forceZeroMin ? [0, 'auto'] : ['auto', 'auto']
  }

  let minVal = Math.min(...values)
  let maxVal = Math.max(...values)

  if (direction === 'lower') {
    if (typeof critThr === 'number' && minVal <= critThr * 1.5) {
      minVal = Math.min(minVal, critThr)
      maxVal = Math.max(maxVal, critThr)
    }
    if (typeof warnThr === 'number' && minVal <= warnThr * 1.25) {
      minVal = Math.min(minVal, warnThr)
      maxVal = Math.max(maxVal, warnThr)
    }
  } else {
    if (typeof critThr === 'number' && maxVal >= critThr * 0.9) {
      minVal = Math.min(minVal, critThr)
      maxVal = Math.max(maxVal, critThr)
    } else if (typeof warnThr === 'number' && maxVal >= warnThr * 0.9) {
      minVal = Math.min(minVal, warnThr)
      maxVal = Math.max(maxVal, warnThr)
    }
  }

  const pad = Math.max((maxVal - minVal) * 0.12, minPad)
  const yMin = forceZeroMin ? 0 : Math.max(0, Number((minVal - pad).toFixed(2)))
  let yMax = Number((maxVal + pad).toFixed(2))
  if (typeof maxCap === 'number') {
    yMax = Math.min(maxCap, yMax)
  }
  if (yMax <= yMin) {
    yMax = Number((yMin + Math.max(minPad, 1)).toFixed(2))
  }
  return [yMin, yMax]
}

export function buildThresholdGradientStops(
  minVal: number,
  maxVal: number,
  warnThr?: number,
  critThr?: number,
  direction: ThresholdDirection = 'upper',
  normalColor: string = DEFAULT_NORMAL_BLUE,
): { isUniform: boolean; solidColor: string; stops: GradientStop[] } {
  if (!Number.isFinite(minVal) || !Number.isFinite(maxVal)) {
    return {
      isUniform: true,
      solidColor: normalColor,
      stops: [
        { offset: '0%', color: normalColor },
        { offset: '100%', color: normalColor },
      ],
    }
  }

  const span = maxVal - minVal
  if (span <= 1e-6) {
    const solid = getThresholdColor(minVal, warnThr, critThr, direction, normalColor)
    return {
      isUniform: true,
      solidColor: solid,
      stops: [
        { offset: '0%', color: solid },
        { offset: '100%', color: solid },
      ],
    }
  }

  const pctStr = (t: number) => {
    const ratio = Math.max(0, Math.min(1, (maxVal - t) / span))
    return `${(ratio * 100).toFixed(3)}%`
  }

  const topColor = getThresholdColor(maxVal, warnThr, critThr, direction, normalColor)
  const botColor = getThresholdColor(minVal, warnThr, critThr, direction, normalColor)
  const stops: GradientStop[] = [{ offset: '0%', color: topColor }]

  if (direction === 'upper') {
    if (typeof critThr === 'number' && critThr > minVal && critThr < maxVal) {
      const off = pctStr(critThr)
      const belowCritColor = typeof warnThr === 'number' && warnThr < critThr
        ? DEFAULT_WARNING_ORANGE
        : normalColor
      stops.push({ offset: off, color: DEFAULT_CRITICAL_RED })
      stops.push({ offset: off, color: belowCritColor })
    }
    if (typeof warnThr === 'number' && warnThr > minVal && warnThr < maxVal) {
      const off = pctStr(warnThr)
      stops.push({ offset: off, color: DEFAULT_WARNING_ORANGE })
      stops.push({ offset: off, color: normalColor })
    }
  } else {
    if (typeof warnThr === 'number' && warnThr > minVal && warnThr < maxVal) {
      const off = pctStr(warnThr)
      const belowWarnColor = typeof critThr === 'number' && critThr < warnThr
        ? DEFAULT_WARNING_ORANGE
        : DEFAULT_CRITICAL_RED
      stops.push({ offset: off, color: normalColor })
      stops.push({ offset: off, color: belowWarnColor })
    }
    if (typeof critThr === 'number' && critThr > minVal && critThr < maxVal) {
      const off = pctStr(critThr)
      stops.push({ offset: off, color: DEFAULT_WARNING_ORANGE })
      stops.push({ offset: off, color: DEFAULT_CRITICAL_RED })
    }
  }

  stops.push({ offset: '100%', color: botColor })

  const hasTransition = stops.length > 2
  const uniformColor = hasTransition
    ? topColor
    : getThresholdColor((minVal + maxVal) / 2, warnThr, critThr, direction, normalColor)

  return {
    isUniform: !hasTransition,
    solidColor: uniformColor,
    stops,
  }
}
