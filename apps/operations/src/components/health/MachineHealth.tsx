import { useEffect, useMemo, useState } from 'react'
import {
  Area,
  AreaChart,
  CartesianGrid,
  Legend,
  Line,
  LineChart,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { apiFetch, WsConnectionStatus } from '../../api/client'
import {
  buildCompareSignalSeries,
  buildMetricSeries,
  buildThresholdGradientStops,
  ChartPoint,
  CompareChartPoint,
  CompareSignalKey,
  computeSystemTemperatureSummary,
  computeThresholdYDomain,
  DEFAULT_BUCKET_MS,
  DEFAULT_CRITICAL_RED,
  DEFAULT_NORMAL_BLUE,
  DEFAULT_WARNING_ORANGE,
  evaluateThresholdBand,
  formatTime,
  getThresholdDirection,
  mergeCompareHistoryWithLive,
  mergeComparePoint,
  mergeDrilldownHistoryWithLive,
  mergeDrilldownPoint,
  MetricSignalKey,
  toFiniteNumber,
} from './telemetrySeries'

interface MachineHealthProps {
  twinData?: any
  telemetrySnap?: any
  wsStatus?: WsConnectionStatus
  userRole?: string | null
  onRefreshState?: () => void
}

type TimeRange = '1m' | '5m' | '15m' | '30m'

const RANGE_SECONDS: Record<TimeRange, number> = {
  '1m': 60,
  '5m': 300,
  '15m': 900,
  '30m': 1800,
}

const PRIMARY_BLUE = DEFAULT_NORMAL_BLUE
const LINE_BLUE_SERIES = {
  l1: '#3B82F6',
  l2: '#60A5FA',
  l3: '#93C5FD',
}
const WARNING_ORANGE = DEFAULT_WARNING_ORANGE
const CRITICAL_RED = DEFAULT_CRITICAL_RED

export default function MachineHealth({
  twinData,
  telemetrySnap,
  wsStatus = 'DISCONNECTED',
  userRole = 'viewer',
  onRefreshState,
}: MachineHealthProps) {
  const [lineFilter, setLineFilter] = useState<string>('all')
  const [classFilter, setClassFilter] = useState<string>('all')
  const [sensorFilter, setSensorFilter] = useState<string>('all_primary')
  const [selectedAssetId, setSelectedAssetId] = useState<string>('L1_PRODUCT_CONVEYOR')
  const [timeRange, setTimeRange] = useState<TimeRange>('5m')
  const [viewMode, setViewMode] = useState<'drilldown' | 'compare' | 'overview'>('drilldown')

  const [assetsCatalog, setAssetsCatalog] = useState<any>(null)
  const [chartSeries, setChartSeries] = useState<ChartPoint[]>([])
  const [compareSeries, setCompareSeries] = useState<CompareChartPoint[]>([])
  const [historyLoading, setHistoryLoading] = useState<boolean>(false)
  const [compareLoading, setCompareLoading] = useState<boolean>(false)
  const [historyError, setHistoryError] = useState<string | null>(null)
  const [restartMsg, setRestartMsg] = useState<string | null>(null)

  // Load 19-asset definitions & initial snapshot
  useEffect(() => {
    apiFetch<any>('/telemetry/assets')
      .then(d => setAssetsCatalog(d))
      .catch(() => {})
  }, [])

  const liveAssets: Record<string, any> = useMemo(() => {
    return telemetrySnap?.assets || assetsCatalog?.assets || {}
  }, [telemetrySnap, assetsCatalog])

  const assetDefs: Record<string, any> = useMemo(() => {
    return assetsCatalog?.definitions || {}
  }, [assetsCatalog])

  const filteredAssetIds = useMemo(() => {
    const ids = Object.keys(liveAssets).length > 0 ? Object.keys(liveAssets) : Object.keys(assetDefs)
    return ids.filter(aid => {
      const a = liveAssets[aid] || assetDefs[aid]
      if (!a) return false
      if (lineFilter === 'shared' && a.line_number !== null) return false
      if (lineFilter !== 'all' && lineFilter !== 'shared' && String(a.line_number) !== lineFilter) return false
      if (classFilter !== 'all' && a.asset_type !== classFilter) return false
      return true
    })
  }, [liveAssets, assetDefs, lineFilter, classFilter])

  useEffect(() => {
    if (filteredAssetIds.length > 0 && !filteredAssetIds.includes(selectedAssetId)) {
      setSelectedAssetId(filteredAssetIds[0])
    }
  }, [filteredAssetIds, selectedAssetId])

  // Load persisted 1 Hz history from SQLite WAL whenever selectedAssetId or timeRange changes
  useEffect(() => {
    if (!selectedAssetId) return
    let active = true
    setChartSeries([])
    setHistoryLoading(true)
    setHistoryError(null)

    const agg = timeRange === '30m' ? '10s' : 'raw'
    apiFetch<any[]>(
      `/history?asset_id=${encodeURIComponent(selectedAssetId)}&range=${timeRange}&aggregation=${agg}&limit=10000`
    )
      .then(rows => {
        if (!active) return
        const nowSec = Date.now() / 1000
        const cutoff = nowSec - RANGE_SECONDS[timeRange]
        if (!Array.isArray(rows) || rows.length === 0) {
          setChartSeries(prev => prev.filter(p => p.ts >= cutoff))
          return
        }
        setChartSeries(prev =>
          mergeDrilldownHistoryWithLive(rows, prev, cutoff, DEFAULT_BUCKET_MS),
        )
      })
      .catch(err => {
        if (active) setHistoryError(err?.message || 'Failed to load telemetry history')
      })
      .finally(() => {
        if (active) setHistoryLoading(false)
      })

    return () => {
      active = false
    }
  }, [selectedAssetId, timeRange])

  // Load 3-line comparison history when Line Comparison mode is active
  useEffect(() => {
    if (viewMode !== 'compare') return
    let active = true
    setCompareLoading(true)

    const agg = timeRange === '30m' ? '10s' : 'raw'
    const lineAssets: Array<{ lineKey: 'l1' | 'l2' | 'l3'; aid: string }> = [
      { lineKey: 'l1', aid: 'L1_PRODUCT_CONVEYOR' },
      { lineKey: 'l2', aid: 'L2_PRODUCT_CONVEYOR' },
      { lineKey: 'l3', aid: 'L3_PRODUCT_CONVEYOR' },
    ]
    Promise.allSettled(
      lineAssets.map(({ aid }) =>
        apiFetch<any[]>(`/history?asset_id=${encodeURIComponent(aid)}&range=${timeRange}&aggregation=${agg}&limit=10000`)
      )
    )
      .then(results => {
        if (!active) return
        const lineHistories = results.map((res, idx) => ({
          lineKey: lineAssets[idx].lineKey,
          rows: res.status === 'fulfilled' && Array.isArray(res.value) ? res.value : [],
        }))
        const nowSec = Date.now() / 1000
        const cutoff = nowSec - RANGE_SECONDS[timeRange]
        setCompareSeries(prev =>
          mergeCompareHistoryWithLive(lineHistories, prev, cutoff, DEFAULT_BUCKET_MS),
        )
      })
      .finally(() => {
        if (active) setCompareLoading(false)
      })

    return () => {
      active = false
    }
  }, [viewMode, timeRange])

  // Append live snapshot / WebSocket points in real time without discarding history or introducing null gaps
  useEffect(() => {
    const srcAssets = telemetrySnap?.assets || {}
    const tsSec = toFiniteNumber(telemetrySnap?.timestamp) ?? (Date.now() / 1000)
    const cutoff = tsSec - RANGE_SECONDS[timeRange]

    const a = srcAssets[selectedAssetId]
    if (a?.signals) {
      const sigs = a.signals
      setChartSeries(prev =>
        mergeDrilldownPoint(
          prev,
          {
            ts: tsSec,
            vibration_mms: toFiniteNumber(sigs.vibration_mms?.value),
            temperature_c: toFiniteNumber(sigs.temperature_c?.value),
            current_amps: toFiniteNumber(sigs.current_amps?.value),
            conveyor_speed: toFiniteNumber(sigs.conveyor_speed?.value),
            hopper_fill_pct: toFiniteNumber(sigs.hopper_fill_pct?.value),
            dispenser_rate: toFiniteNumber(sigs.dispenser_rate?.value),
            optical_ball_count: toFiniteNumber(sigs.optical_ball_count?.value),
          },
          cutoff,
          DEFAULT_BUCKET_MS,
        ),
      )
    }

    const l1 = srcAssets.L1_PRODUCT_CONVEYOR?.signals
    const l2 = srcAssets.L2_PRODUCT_CONVEYOR?.signals
    const l3 = srcAssets.L3_PRODUCT_CONVEYOR?.signals
    if (l1 || l2 || l3) {
      setCompareSeries(prev =>
        mergeComparePoint(
          prev,
          {
            ts: tsSec,
            l1_vibration_mms: toFiniteNumber(l1?.vibration_mms?.value),
            l2_vibration_mms: toFiniteNumber(l2?.vibration_mms?.value),
            l3_vibration_mms: toFiniteNumber(l3?.vibration_mms?.value),
            l1_temperature_c: toFiniteNumber(l1?.temperature_c?.value),
            l2_temperature_c: toFiniteNumber(l2?.temperature_c?.value),
            l3_temperature_c: toFiniteNumber(l3?.temperature_c?.value),
            l1_current_amps: toFiniteNumber(l1?.current_amps?.value),
            l2_current_amps: toFiniteNumber(l2?.current_amps?.value),
            l3_current_amps: toFiniteNumber(l3?.current_amps?.value),
            l1_conveyor_speed: toFiniteNumber(l1?.conveyor_speed?.value),
            l2_conveyor_speed: toFiniteNumber(l2?.conveyor_speed?.value),
            l3_conveyor_speed: toFiniteNumber(l3?.conveyor_speed?.value),
          },
          cutoff,
          DEFAULT_BUCKET_MS,
        ),
      )
    }
  }, [telemetrySnap, selectedAssetId, timeRange])

  // Also merge higher-frequency WebSocket twinData updates into 500ms buckets cleanly
  useEffect(() => {
    const twinAssets = twinData?.assets || {}
    const tsSec = toFiniteNumber(twinData?.timestamp)
    if (tsSec === null) return
    const cutoff = tsSec - RANGE_SECONDS[timeRange]

    const a = twinAssets[selectedAssetId]
    if (a) {
      const lineMatch = /^L([123])_PRODUCT_CONVEYOR$/.exec(selectedAssetId)
      const lineSpeed = lineMatch
        ? toFiniteNumber(twinData?.lines?.[lineMatch[1]]?.conveyor_speed_mm_s)
        : null
      const hopperFillPct =
        toFiniteNumber(a.hopper_fill_pct) ??
        (typeof a.hopper_level === 'number' && typeof a.hopper_capacity === 'number' && a.hopper_capacity > 0
          ? Number(((a.hopper_level / a.hopper_capacity) * 100).toFixed(3))
          : null)
      setChartSeries(prev =>
        mergeDrilldownPoint(
          prev,
          {
            ts: tsSec,
            vibration_mms: toFiniteNumber(a.vibration_mms),
            temperature_c: toFiniteNumber(a.temperature_c),
            current_amps: toFiniteNumber(a.current_amps),
            conveyor_speed: lineSpeed,
            hopper_fill_pct: hopperFillPct,
          },
          cutoff,
          DEFAULT_BUCKET_MS,
        ),
      )
    }

    const l1 = twinAssets.L1_PRODUCT_CONVEYOR
    const l2 = twinAssets.L2_PRODUCT_CONVEYOR
    const l3 = twinAssets.L3_PRODUCT_CONVEYOR
    if (l1 || l2 || l3) {
      setCompareSeries(prev =>
        mergeComparePoint(
          prev,
          {
            ts: tsSec,
            l1_vibration_mms: toFiniteNumber(l1?.vibration_mms),
            l2_vibration_mms: toFiniteNumber(l2?.vibration_mms),
            l3_vibration_mms: toFiniteNumber(l3?.vibration_mms),
            l1_temperature_c: toFiniteNumber(l1?.temperature_c),
            l2_temperature_c: toFiniteNumber(l2?.temperature_c),
            l3_temperature_c: toFiniteNumber(l3?.temperature_c),
            l1_current_amps: toFiniteNumber(l1?.current_amps),
            l2_current_amps: toFiniteNumber(l2?.current_amps),
            l3_current_amps: toFiniteNumber(l3?.current_amps),
            l1_conveyor_speed: toFiniteNumber(twinData?.lines?.['1']?.conveyor_speed_mm_s),
            l2_conveyor_speed: toFiniteNumber(twinData?.lines?.['2']?.conveyor_speed_mm_s),
            l3_conveyor_speed: toFiniteNumber(twinData?.lines?.['3']?.conveyor_speed_mm_s),
          },
          cutoff,
          DEFAULT_BUCKET_MS,
        ),
      )
    }
  }, [twinData, selectedAssetId, timeRange])

  const selectedAsset = liveAssets[selectedAssetId]
  const selectedDef = assetDefs[selectedAssetId]
  const fleetHealth = telemetrySnap?.fleet_health || twinData?.fleet_health || assetsCatalog?.fleet_health
  const systemTempSummary = useMemo(
    () => computeSystemTemperatureSummary(liveAssets, fleetHealth),
    [liveAssets, fleetHealth],
  )

  const sigs = selectedAsset?.signals || {}
  const vibSig = sigs.vibration_mms
  const tempSig = sigs.temperature_c
  const currSig = sigs.current_amps

  const canApproveRestart = userRole === 'operator' || userRole === 'admin'

  const approveRestart = async (assetId: string) => {
    setRestartMsg(null)
    try {
      const res = await apiFetch<any>(`/alarms/assets/${encodeURIComponent(assetId)}/approve-restart`, {
        method: 'POST',
      })
      setRestartMsg(`Restart approved for ${res.asset_id}`)
      onRefreshState?.()
    } catch (err: any) {
      setRestartMsg(`Approval blocked: ${err.message}`)
    }
  }

  const renderMetricGraph = (
    title: string,
    dataKey: MetricSignalKey,
    sigObj: any,
    unit: string,
    gradId: string,
  ) => {
    const direction = getThresholdDirection(dataKey)
    const val = toFiniteNumber(sigObj?.value)
    const qual = sigObj?.quality || 'MISSING'
    const warnThr =
      toFiniteNumber(sigObj?.thresholds?.warning) ??
      (dataKey === 'hopper_fill_pct' ? 20.0 : undefined)
    const critThr =
      toFiniteNumber(sigObj?.thresholds?.critical) ??
      (dataKey === 'hopper_fill_pct' ? 10.0 : undefined)
    const metricSeries = buildMetricSeries(chartSeries, dataKey)
    const numericVals = metricSeries.map(p => p.value)
    const hasPoints = numericVals.length > 0
    const isRateOrSpeed = dataKey === 'conveyor_speed' || dataKey === 'dispenser_rate'
    const yDomain = computeThresholdYDomain(numericVals, warnThr, critThr, {
      forceZeroMin: isRateOrSpeed,
      minPad: dataKey === 'temperature_c' ? 1.5 : dataKey === 'hopper_fill_pct' ? 2.0 : 0.4,
      direction,
      maxCap: dataKey === 'hopper_fill_pct' ? 100 : undefined,
    })

    const dataMin = hasPoints ? Math.min(...numericVals) : 0
    const dataMax = hasPoints ? Math.max(...numericVals) : 0
    const strokeGrad = buildThresholdGradientStops(
      dataMin,
      dataMax,
      warnThr,
      critThr,
      direction,
      PRIMARY_BLUE,
    )
    const areaBottom = typeof yDomain[0] === 'number' ? Math.min(yDomain[0], dataMin) : dataMin
    const fillGrad = buildThresholdGradientStops(
      areaBottom,
      dataMax,
      warnThr,
      critThr,
      direction,
      PRIMARY_BLUE,
    )
    const strokeGradId = `${gradId}-stroke`
    const fillGradId = `${gradId}-fill`

    const { isWarn, isCrit } = evaluateThresholdBand(val, warnThr, critThr, direction)

    return (
      <div
        className={`bg-[#111113] border rounded-2xl p-4 flex flex-col justify-between h-full min-h-[268px] space-y-3 ${
          isCrit ? 'border-red-500/50' : isWarn ? 'border-orange-500/40' : 'border-[#27272A]'
        }`}
      >
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="text-[11px] uppercase tracking-wider text-zinc-400 font-semibold">{title}</div>
            <div className="flex items-baseline gap-2 mt-1">
              <span
                className={`text-2xl font-bold font-mono ${
                  isCrit ? 'text-red-400' : isWarn ? 'text-orange-400' : 'text-[#FAFAFA]'
                }`}
              >
                {val !== null ? val.toFixed(2) : '—'}
              </span>
              <span className="text-xs font-mono text-zinc-400">{unit}</span>
            </div>
          </div>
          <div className="flex flex-col items-end gap-1">
            <span
              className={`px-2 py-0.5 rounded text-[10px] font-mono font-bold ${
                qual === 'FRESH'
                  ? 'bg-green-950/60 text-green-400 border border-green-500/40'
                  : qual === 'DRIFTED'
                  ? 'bg-yellow-950/60 text-yellow-300 border border-yellow-500/40'
                  : 'bg-orange-950/60 text-orange-300 border border-orange-500/40'
              }`}
            >
              {qual} · SIMULATED
            </span>
            {sigObj?.component_id && (
              <span className="text-[10px] font-mono text-zinc-500">CAD: {sigObj.component_id}</span>
            )}
          </div>
        </div>

        <div className="h-44 w-full">
          {!hasPoints ? (
            <div className="h-full flex items-center justify-center border border-dashed border-[#27272A] rounded-xl text-xs font-mono text-zinc-500 text-center px-4">
              {historyLoading
                ? 'Loading persisted 1 Hz telemetry...'
                : `No persisted samples for ${selectedAssetId} (${title}) in last ${timeRange}. Start system to record live telemetry.`}
            </div>
          ) : (
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={metricSeries} margin={{ top: 10, right: 14, left: -10, bottom: 2 }}>
                <defs>
                  <linearGradient id={strokeGradId} x1="0" y1="0" x2="0" y2="1">
                    {strokeGrad.stops.map((st, i) => (
                      <stop key={`s-${i}`} offset={st.offset} stopColor={st.color} stopOpacity={1} />
                    ))}
                  </linearGradient>
                  <linearGradient id={fillGradId} x1="0" y1="0" x2="0" y2="1">
                    {fillGrad.stops.map((st, i) => {
                      const pct = parseFloat(st.offset)
                      const op = Number.isFinite(pct)
                        ? Number((0.28 - (pct / 100) * 0.25).toFixed(3))
                        : 0.14
                      return (
                        <stop key={`f-${i}`} offset={st.offset} stopColor={st.color} stopOpacity={op} />
                      )
                    })}
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="#222226" />
                <XAxis
                  dataKey="ts"
                  type="number"
                  domain={metricSeries.length > 1 ? ['dataMin', 'dataMax'] : ['auto', 'auto']}
                  tickFormatter={(v) => formatTime(Number(v))}
                  tick={{ fill: '#71717a', fontSize: 10 }}
                  minTickGap={24}
                />
                <YAxis
                  domain={yDomain}
                  tick={{ fill: '#71717a', fontSize: 10 }}
                  width={42}
                />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#09090b',
                    borderColor: '#27272a',
                    borderRadius: '0.75rem',
                    fontSize: '11px',
                    fontFamily: 'monospace',
                  }}
                  labelFormatter={(v) => formatTime(Number(v))}
                  formatter={(v: any) => [`${v ?? 'MISSING'} ${unit}`, title]}
                />
                <Legend wrapperStyle={{ fontSize: '10px', fontFamily: 'monospace' }} />
                {typeof warnThr === 'number' && (
                  <ReferenceLine
                    y={warnThr}
                    stroke={WARNING_ORANGE}
                    strokeDasharray="4 4"
                    label={{ value: `Warn ${warnThr}`, fill: WARNING_ORANGE, fontSize: 9 }}
                  />
                )}
                {typeof critThr === 'number' && (
                  <ReferenceLine
                    y={critThr}
                    stroke={CRITICAL_RED}
                    strokeDasharray="4 4"
                    label={{ value: `Crit ${critThr}`, fill: CRITICAL_RED, fontSize: 9 }}
                  />
                )}
                <Area
                  type="monotone"
                  dataKey="value"
                  name={`${title} (${unit})`}
                  stroke={strokeGrad.isUniform ? strokeGrad.solidColor : `url(#${strokeGradId})`}
                  strokeWidth={2}
                  fill={`url(#${fillGradId})`}
                  dot={false}
                  activeDot={{ r: 4, fill: PRIMARY_BLUE, stroke: '#FAFAFA', strokeWidth: 1.5 }}
                  connectNulls={true}
                  isAnimationActive={false}
                />
              </AreaChart>
            </ResponsiveContainer>
          )}
        </div>
      </div>
    )
  }

  const renderCompareGraph = (
    title: string,
    signalKey: CompareSignalKey,
    unit: string,
  ) => {
    const l1Sig = liveAssets.L1_PRODUCT_CONVEYOR?.signals?.[signalKey]
    const l2Sig = liveAssets.L2_PRODUCT_CONVEYOR?.signals?.[signalKey]
    const l3Sig = liveAssets.L3_PRODUCT_CONVEYOR?.signals?.[signalKey]
    const warnThr =
      toFiniteNumber(l1Sig?.thresholds?.warning) ??
      toFiniteNumber(l2Sig?.thresholds?.warning) ??
      toFiniteNumber(l3Sig?.thresholds?.warning) ??
      undefined
    const critThr =
      toFiniteNumber(l1Sig?.thresholds?.critical) ??
      toFiniteNumber(l2Sig?.thresholds?.critical) ??
      toFiniteNumber(l3Sig?.thresholds?.critical) ??
      undefined

    const signalSeries = buildCompareSignalSeries(compareSeries, signalKey)
    const l1Vals = signalSeries.map(p => p.l1).filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
    const l2Vals = signalSeries.map(p => p.l2).filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
    const l3Vals = signalSeries.map(p => p.l3).filter((v): v is number => typeof v === 'number' && Number.isFinite(v))
    const cmpNumericVals = [...l1Vals, ...l2Vals, ...l3Vals]
    const hasPoints = cmpNumericVals.length > 0
    const cmpYDomain = computeThresholdYDomain(cmpNumericVals, warnThr, critThr, {
      forceZeroMin: signalKey === 'conveyor_speed',
      minPad: signalKey === 'temperature_c' ? 1.5 : 0.4,
      direction: 'upper',
    })

    const l1Grad = l1Vals.length > 0
      ? buildThresholdGradientStops(Math.min(...l1Vals), Math.max(...l1Vals), warnThr, critThr, 'upper', LINE_BLUE_SERIES.l1)
      : { isUniform: true, solidColor: LINE_BLUE_SERIES.l1, stops: [] }
    const l2Grad = l2Vals.length > 0
      ? buildThresholdGradientStops(Math.min(...l2Vals), Math.max(...l2Vals), warnThr, critThr, 'upper', LINE_BLUE_SERIES.l2)
      : { isUniform: true, solidColor: LINE_BLUE_SERIES.l2, stops: [] }
    const l3Grad = l3Vals.length > 0
      ? buildThresholdGradientStops(Math.min(...l3Vals), Math.max(...l3Vals), warnThr, critThr, 'upper', LINE_BLUE_SERIES.l3)
      : { isUniform: true, solidColor: LINE_BLUE_SERIES.l3, stops: [] }

    const l1GradId = `cmpStroke-${signalKey}-l1`
    const l2GradId = `cmpStroke-${signalKey}-l2`
    const l3GradId = `cmpStroke-${signalKey}-l3`

    const l1Val = toFiniteNumber(l1Sig?.value)
    const l2Val = toFiniteNumber(l2Sig?.value)
    const l3Val = toFiniteNumber(l3Sig?.value)

    return (
      <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-4 flex flex-col justify-between min-h-[268px] space-y-3">
        <div className="flex items-start justify-between gap-2">
          <div>
            <div className="text-[11px] uppercase tracking-wider text-zinc-400 font-semibold">
              {title} · Line 1 vs Line 2 vs Line 3
            </div>
            <div className="flex flex-wrap items-center gap-3 mt-1 text-xs font-mono">
              <span className="text-zinc-300">
                L1: <strong className="text-[#FAFAFA]">{l1Val !== null ? l1Val.toFixed(2) : '—'}</strong>
              </span>
              <span className="text-zinc-300">
                L2: <strong className="text-[#FAFAFA]">{l2Val !== null ? l2Val.toFixed(2) : '—'}</strong>
              </span>
              <span className="text-zinc-300">
                L3: <strong className="text-[#FAFAFA]">{l3Val !== null ? l3Val.toFixed(2) : '—'}</strong>
              </span>
              <span className="text-zinc-500">{unit}</span>
              {signalKey === 'temperature_c' && systemTempSummary.meanTempC !== null && (
                <span className="text-zinc-400 border-l border-[#27272A] pl-2.5">
                  Sys Mean: <strong className="text-[#FAFAFA]">{systemTempSummary.meanTempC.toFixed(1)} °C</strong>
                  {systemTempSummary.maxTempC !== null && (
                    <>
                      {' · '}Peak: <strong className="text-zinc-200">{systemTempSummary.maxTempC.toFixed(1)} °C</strong>
                    </>
                  )}
                </span>
              )}
            </div>
          </div>
          <span className="text-[10px] font-mono text-zinc-500 uppercase">Blue Tonal Series</span>
        </div>

        <div className="h-44 w-full">
          {!hasPoints ? (
            <div className="h-full flex items-center justify-center border border-dashed border-[#27272A] rounded-xl text-xs font-mono text-zinc-500 text-center px-4">
              {compareLoading
                ? 'Loading 3-line comparison telemetry...'
                : `No persisted samples for ${title} in last ${timeRange}.`}
            </div>
          ) : (
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={signalSeries} margin={{ top: 10, right: 14, left: -10, bottom: 2 }}>
                <defs>
                  {!l1Grad.isUniform && (
                    <linearGradient id={l1GradId} x1="0" y1="0" x2="0" y2="1">
                      {l1Grad.stops.map((st, i) => (
                        <stop key={`l1-${i}`} offset={st.offset} stopColor={st.color} stopOpacity={1} />
                      ))}
                    </linearGradient>
                  )}
                  {!l2Grad.isUniform && (
                    <linearGradient id={l2GradId} x1="0" y1="0" x2="0" y2="1">
                      {l2Grad.stops.map((st, i) => (
                        <stop key={`l2-${i}`} offset={st.offset} stopColor={st.color} stopOpacity={1} />
                      ))}
                    </linearGradient>
                  )}
                  {!l3Grad.isUniform && (
                    <linearGradient id={l3GradId} x1="0" y1="0" x2="0" y2="1">
                      {l3Grad.stops.map((st, i) => (
                        <stop key={`l3-${i}`} offset={st.offset} stopColor={st.color} stopOpacity={1} />
                      ))}
                    </linearGradient>
                  )}
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="#222226" />
                <XAxis
                  dataKey="ts"
                  type="number"
                  domain={signalSeries.length > 1 ? ['dataMin', 'dataMax'] : ['auto', 'auto']}
                  tickFormatter={(v) => formatTime(Number(v))}
                  tick={{ fill: '#71717a', fontSize: 10 }}
                  minTickGap={24}
                />
                <YAxis
                  domain={cmpYDomain}
                  tick={{ fill: '#71717a', fontSize: 10 }}
                  width={42}
                />
                <Tooltip
                  contentStyle={{
                    backgroundColor: '#09090b',
                    borderColor: '#27272a',
                    borderRadius: '0.75rem',
                    fontSize: '11px',
                    fontFamily: 'monospace',
                  }}
                  labelFormatter={(v) => formatTime(Number(v))}
                  formatter={(v: any, name: string) => [`${v ?? 'MISSING'} ${unit}`, name]}
                />
                <Legend wrapperStyle={{ fontSize: '10px', fontFamily: 'monospace' }} />
                {typeof warnThr === 'number' && (
                  <ReferenceLine
                    y={warnThr}
                    stroke={WARNING_ORANGE}
                    strokeDasharray="4 4"
                    label={{ value: `Warn ${warnThr}`, fill: WARNING_ORANGE, fontSize: 9 }}
                  />
                )}
                {typeof critThr === 'number' && (
                  <ReferenceLine
                    y={critThr}
                    stroke={CRITICAL_RED}
                    strokeDasharray="4 4"
                    label={{ value: `Crit ${critThr}`, fill: CRITICAL_RED, fontSize: 9 }}
                  />
                )}
                <Line
                  type="monotone"
                  dataKey="l1"
                  name="Line 1"
                  stroke={l1Grad.isUniform ? l1Grad.solidColor : `url(#${l1GradId})`}
                  strokeWidth={2}
                  dot={false}
                  activeDot={{ r: 4, fill: LINE_BLUE_SERIES.l1, stroke: '#FAFAFA', strokeWidth: 1.5 }}
                  connectNulls={true}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="l2"
                  name="Line 2"
                  stroke={l2Grad.isUniform ? l2Grad.solidColor : `url(#${l2GradId})`}
                  strokeWidth={2}
                  strokeDasharray="6 3"
                  dot={false}
                  activeDot={{ r: 4, fill: LINE_BLUE_SERIES.l2, stroke: '#FAFAFA', strokeWidth: 1.5 }}
                  connectNulls={true}
                  isAnimationActive={false}
                />
                <Line
                  type="monotone"
                  dataKey="l3"
                  name="Line 3"
                  stroke={l3Grad.isUniform ? l3Grad.solidColor : `url(#${l3GradId})`}
                  strokeWidth={2}
                  strokeDasharray="2 2"
                  dot={false}
                  activeDot={{ r: 4, fill: LINE_BLUE_SERIES.l3, stroke: '#FAFAFA', strokeWidth: 1.5 }}
                  connectNulls={true}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          )}
        </div>
      </div>
    )
  }

  return (
    <div className="space-y-5">
      {/* Header & Controls */}
      <div className="flex flex-wrap justify-between items-start gap-4">
        <div>
          <h2 className="text-lg font-bold tracking-tight text-[#FAFAFA]">Machine Health &amp; Virtual Telemetry</h2>
          <p className="text-xs text-zinc-400 mt-0.5">
            19 monitored asset groups · Coupled Vibration, Temperature &amp; Current · 1 Hz SQLite WAL + {wsStatus}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="bg-[#111113] border border-[#27272A] rounded-xl p-1 flex text-xs">
            <button
              onClick={() => setViewMode('drilldown')}
              className={`px-3 py-1.5 rounded-lg font-semibold transition ${
                viewMode === 'drilldown' ? 'bg-[#FAFAFA] text-[#09090B]' : 'text-zinc-400 hover:text-white hover:bg-[#1C1C20]'
              }`}
            >
              Asset Drill-Down
            </button>
            <button
              onClick={() => setViewMode('compare')}
              className={`px-3 py-1.5 rounded-lg font-semibold transition ${
                viewMode === 'compare' ? 'bg-[#FAFAFA] text-[#09090B]' : 'text-zinc-400 hover:text-white hover:bg-[#1C1C20]'
              }`}
            >
              Line Comparison
            </button>
            <button
              onClick={() => setViewMode('overview')}
              className={`px-3 py-1.5 rounded-lg font-semibold transition ${
                viewMode === 'overview' ? 'bg-[#FAFAFA] text-[#09090B]' : 'text-zinc-400 hover:text-white hover:bg-[#1C1C20]'
              }`}
            >
              19-Asset Overview
            </button>
          </div>

          <div className="bg-[#111113] border border-[#27272A] rounded-xl p-1 flex text-xs">
            {(['1m', '5m', '15m', '30m'] as const).map(tr => (
              <button
                key={tr}
                onClick={() => setTimeRange(tr)}
                className={`px-2.5 py-1.5 rounded-lg font-mono font-semibold uppercase transition ${
                  timeRange === tr
                    ? 'bg-[#1C1C20] text-[#FAFAFA] border border-[#3F3F46]'
                    : 'text-zinc-400 hover:text-white hover:bg-[#1C1C20]/60'
                }`}
              >
                {tr}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Fleet Health & Combined System Temperature Summary Bar */}
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3 text-xs font-mono">
        <div className="bg-[#111113] border border-[#27272A] p-3.5 rounded-xl">
          <span className="text-zinc-500 uppercase text-[10px] block">Worst Local Asset Health</span>
          <span className={`text-xl font-bold mt-1 block ${
            (fleetHealth?.min_health ?? 100) < 60 ? 'text-red-400' :
            (fleetHealth?.min_health ?? 100) < 85 ? 'text-yellow-400' : 'text-green-400'
          }`}>
            {fleetHealth?.min_health != null ? `${Number(fleetHealth.min_health).toFixed(1)}%` : '—'}
          </span>
          <span className="text-zinc-400 text-[11px] truncate block">{fleetHealth?.worst_asset_id || 'Awaiting telemetry'}</span>
        </div>
        <div className="bg-[#111113] border border-[#27272A] p-3.5 rounded-xl">
          <span className="text-zinc-500 uppercase text-[10px] block">Fleet Mean Health</span>
          <span className="text-xl font-bold text-[#FAFAFA] mt-1 block">
            {fleetHealth?.mean_health != null ? `${Number(fleetHealth.mean_health).toFixed(1)}%` : '—'}
          </span>
          <span className="text-zinc-400 text-[11px] truncate block">Model: {fleetHealth?.model_version || 'health-model-v1.0.0'}</span>
        </div>
        <div className="bg-[#111113] border border-[#27272A] p-3.5 rounded-xl">
          <span className="text-zinc-500 uppercase text-[10px] block">System Mean Temp</span>
          <span className={`text-xl font-bold mt-1 block ${
            (systemTempSummary.maxTempC ?? 0) >= 95 ? 'text-red-400' :
            (systemTempSummary.maxTempC ?? 0) >= 65 ? 'text-orange-400' : 'text-[#FAFAFA]'
          }`}>
            {systemTempSummary.meanTempC !== null ? `${systemTempSummary.meanTempC.toFixed(1)} °C` : '—'}
          </span>
          <span className="text-zinc-400 text-[11px] truncate block">
            {systemTempSummary.maxTempC !== null
              ? `Peak: ${systemTempSummary.maxTempC.toFixed(1)} °C (${systemTempSummary.hottestAssetId || '—'})`
              : 'Awaiting telemetry'}
          </span>
        </div>
        <div className="bg-[#111113] border border-[#27272A] p-3.5 rounded-xl">
          <span className="text-zinc-500 uppercase text-[10px] block">Protected / Stopped</span>
          <span className={`text-xl font-bold mt-1 block ${(fleetHealth?.protected_assets?.length || 0) > 0 ? 'text-red-400' : 'text-green-400'}`}>
            {fleetHealth?.protected_assets?.length ?? 0}
          </span>
          <span className="text-zinc-400 text-[11px] truncate block">
            {fleetHealth?.protected_assets?.length ? fleetHealth.protected_assets.join(', ') : 'All 19 assets nominal'}
          </span>
        </div>
        <div className="bg-[#111113] border border-[#27272A] p-3.5 rounded-xl">
          <span className="text-zinc-500 uppercase text-[10px] block">Stream Provenance</span>
          <span className="text-sm font-bold text-zinc-200 mt-1.5 block">SIMULATED / MODELLED</span>
          <span className="text-zinc-500 text-[11px]">WS Stream: {wsStatus}</span>
        </div>
      </div>

      {/* Filters Row */}
      <div className="bg-[#111113] border border-[#27272A] rounded-xl p-3 flex flex-wrap gap-2.5 items-center text-xs">
        <select
          value={lineFilter}
          onChange={e => setLineFilter(e.target.value)}
          className="bg-[#09090B] border border-[#27272A] rounded-lg px-3 py-1.5 text-zinc-200 font-mono focus:outline-none focus:border-zinc-400"
        >
          <option value="all">All Lines + Shared</option>
          <option value="1">Line 1</option>
          <option value="2">Line 2</option>
          <option value="3">Line 3</option>
          <option value="shared">Shared Main Conveyor</option>
        </select>

        <select
          value={classFilter}
          onChange={e => setClassFilter(e.target.value)}
          className="bg-[#09090B] border border-[#27272A] rounded-lg px-3 py-1.5 text-zinc-200 font-mono focus:outline-none focus:border-zinc-400"
        >
          <option value="all">All Machine Groups (19)</option>
          <option value="hopper_chute_dispenser">Feed Units (12)</option>
          <option value="production_conveyor">Production Conveyors (3)</option>
          <option value="main_conveyor">Main Box Conveyor (1)</option>
          <option value="transfer_branch">Box Transfer Branches (3)</option>
        </select>

        <select
          value={selectedAssetId}
          onChange={e => setSelectedAssetId(e.target.value)}
          className="bg-[#09090B] border border-[#27272A] rounded-lg px-3 py-1.5 text-[#FAFAFA] font-mono font-bold flex-1 min-w-[220px] focus:outline-none focus:border-zinc-400"
        >
          {filteredAssetIds.map(aid => (
            <option key={aid} value={aid}>
              {aid} — {liveAssets[aid]?.name || assetDefs[aid]?.name || aid}
            </option>
          ))}
        </select>

        <select
          value={sensorFilter}
          onChange={e => setSensorFilter(e.target.value)}
          className="bg-[#09090B] border border-[#27272A] rounded-lg px-3 py-1.5 text-zinc-200 font-mono focus:outline-none focus:border-zinc-400"
        >
          <option value="all_primary">All Primary Graphs (2-Col Grid)</option>
          <option value="vibration_mms">Vibration Only</option>
          <option value="temperature_c">Temperature Only</option>
          <option value="current_amps">Current Only</option>
          <option value="conveyor_speed">Conveyor Speed Only</option>
          <option value="hopper_fill_pct">Hopper Level Only</option>
        </select>
      </div>

      {historyError && (
        <div className="bg-red-950/60 border border-red-500/50 rounded-xl p-3 text-xs font-mono text-red-200">
          History Query Error: {historyError}
        </div>
      )}

      {restartMsg && (
        <div className="bg-[#141417] border border-[#3F3F46] rounded-xl p-3 text-xs font-mono text-zinc-200">
          {restartMsg}
        </div>
      )}

      {viewMode === 'compare' ? (
        <div className="space-y-4">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-stretch">
            {renderCompareGraph('VIBRATION', 'vibration_mms', 'mm/s')}
            {renderCompareGraph('TEMPERATURE', 'temperature_c', '°C')}
            {renderCompareGraph('CURRENT', 'current_amps', 'A')}
            {renderCompareGraph('CONVEYOR SPEED', 'conveyor_speed', 'mm/s')}
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            {[1, 2, 3].map(ln => {
              const convId = `L${ln}_PRODUCT_CONVEYOR`
              const conv = liveAssets[convId]
              const cs = conv?.signals || {}
              const branchId = `L${ln}_BOX_BRANCH`
              const br = liveAssets[branchId]
              const feeds = [1, 2, 3, 4].map(pos => liveAssets[`L${ln}_P${pos}_FEED`]).filter(Boolean)
              const worstFeed = feeds.reduce((min: any, f: any) => (!min || (f.health_score ?? 100) < (min.health_score ?? 100) ? f : min), null)

              const vibVal = cs.vibration_mms?.value
              const tempVal = cs.temperature_c?.value
              const vibWarn = cs.vibration_mms?.thresholds?.warning
              const vibCrit = cs.vibration_mms?.thresholds?.critical
              const tempWarn = cs.temperature_c?.thresholds?.warning
              const tempCrit = cs.temperature_c?.thresholds?.critical

              return (
                <div key={ln} className="bg-[#111113] border border-[#27272A] rounded-2xl p-4 space-y-3">
                  <div className="flex justify-between items-center border-b border-[#27272A] pb-2.5">
                    <div>
                      <div className="text-[10px] font-mono uppercase tracking-widest text-zinc-400">Production Line {ln}</div>
                      <div className="text-sm font-bold text-[#FAFAFA] mt-0.5">{convId}</div>
                    </div>
                    <button
                      onClick={() => { setSelectedAssetId(convId); setViewMode('drilldown') }}
                      className="text-xs font-mono text-zinc-300 hover:text-[#FAFAFA] underline transition"
                    >
                      Inspect →
                    </button>
                  </div>
                  <div className="grid grid-cols-2 gap-2.5 text-xs font-mono">
                    <div className="bg-[#09090B] border border-[#27272A] rounded-xl p-2.5">
                      <div className="text-[10px] text-zinc-500">VIBRATION</div>
                      <div className={`text-sm font-bold mt-0.5 ${
                        typeof vibVal === 'number' && typeof vibCrit === 'number' && vibVal >= vibCrit ? 'text-red-400' :
                        typeof vibVal === 'number' && typeof vibWarn === 'number' && vibVal >= vibWarn ? 'text-orange-400' : 'text-[#FAFAFA]'
                      }`}>
                        {typeof vibVal === 'number' ? `${vibVal.toFixed(2)} mm/s` : '—'}
                      </div>
                    </div>
                    <div className="bg-[#09090B] border border-[#27272A] rounded-xl p-2.5">
                      <div className="text-[10px] text-zinc-500">TEMPERATURE</div>
                      <div className={`text-sm font-bold mt-0.5 ${
                        typeof tempVal === 'number' && typeof tempCrit === 'number' && tempVal >= tempCrit ? 'text-red-400' :
                        typeof tempVal === 'number' && typeof tempWarn === 'number' && tempVal >= tempWarn ? 'text-orange-400' : 'text-[#FAFAFA]'
                      }`}>
                        {typeof tempVal === 'number' ? `${tempVal.toFixed(1)} °C` : '—'}
                      </div>
                    </div>
                    <div className="bg-[#09090B] border border-[#27272A] rounded-xl p-2.5">
                      <div className="text-[10px] text-zinc-500">CURRENT</div>
                      <div className="text-sm font-bold text-[#FAFAFA] mt-0.5">
                        {typeof cs.current_amps?.value === 'number' ? `${cs.current_amps.value.toFixed(2)} A` : '—'}
                      </div>
                    </div>
                    <div className="bg-[#09090B] border border-[#27272A] rounded-xl p-2.5">
                      <div className="text-[10px] text-zinc-500">HEALTH</div>
                      <div className={`text-sm font-bold mt-0.5 ${
                        (conv?.health_score ?? 100) < 60 ? 'text-red-400' :
                        (conv?.health_score ?? 100) < 85 ? 'text-yellow-400' : 'text-green-400'
                      }`}>
                        {typeof conv?.health_score === 'number' ? `${conv.health_score.toFixed(2)}%` : '—'}
                      </div>
                    </div>
                  </div>
                  <div className="text-[11px] font-mono text-zinc-400 space-y-1 pt-2 border-t border-[#27272A]">
                    <div className="flex justify-between">
                      <span>Transfer Branch ({branchId}):</span>
                      <span className="text-zinc-200">{br?.health_score != null ? `${Number(br.health_score).toFixed(2)}%` : '—'}</span>
                    </div>
                    <div className="flex justify-between">
                      <span>Lowest Feed Health:</span>
                      <span className="text-zinc-200">{worstFeed ? `${worstFeed.asset_id}: ${Number(worstFeed.health_score).toFixed(2)}%` : '—'}</span>
                    </div>
                  </div>
                </div>
              )
            })}
          </div>
        </div>
      ) : viewMode === 'overview' ? (
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          {filteredAssetIds
            .slice()
            .sort((a, b) => (liveAssets[a]?.health_score ?? 100) - (liveAssets[b]?.health_score ?? 100))
            .map(aid => {
              const a = liveAssets[aid]
              const s = a?.signals || {}
              const health = a?.health_score
              return (
                <div
                  key={aid}
                  onClick={() => { setSelectedAssetId(aid); setViewMode('drilldown') }}
                  className={`bg-[#111113] border rounded-2xl p-4 cursor-pointer transition hover:border-[#3F3F46] hover:bg-[#1C1C20]/40 ${
                    a?.protected_stopped || a?.fault_state === 'CRITICAL' || a?.fault_state === 'UNAVAILABLE'
                      ? 'border-red-500/70'
                      : a?.fault_state === 'DEGRADED' || a?.fault_state === 'WARNING' || a?.fault_state === 'ERROR'
                      ? 'border-orange-500/70'
                      : 'border-[#27272A]'
                  }`}
                >
                  <div className="flex justify-between items-start mb-2">
                    <div>
                      <div className="font-mono font-bold text-sm text-[#FAFAFA]">{aid}</div>
                      <div className="text-[11px] text-zinc-400">{a?.name}</div>
                    </div>
                    <span className={`text-[10px] font-mono px-2 py-0.5 rounded font-bold ${
                      a?.protected_stopped || a?.fault_state === 'CRITICAL' || a?.fault_state === 'UNAVAILABLE'
                        ? 'bg-red-950/60 text-red-300 border border-red-500/50'
                        : a?.fault_state === 'NORMAL'
                        ? 'bg-green-950/60 text-green-400 border border-green-500/40'
                        : 'bg-yellow-950/60 text-yellow-300 border border-yellow-500/40'
                    }`}>
                      {a?.fault_state || 'UNKNOWN'}
                    </span>
                  </div>
                  <div className="grid grid-cols-4 gap-2 text-[11px] font-mono pt-2 border-t border-[#27272A]">
                    <div>
                      <div className="text-zinc-500 text-[9px]">HEALTH</div>
                      <div className="text-[#FAFAFA] font-bold">{typeof health === 'number' ? `${health.toFixed(1)}%` : '—'}</div>
                    </div>
                    <div>
                      <div className="text-zinc-500 text-[9px]">VIB</div>
                      <div className="text-zinc-200">{typeof s.vibration_mms?.value === 'number' ? `${s.vibration_mms.value.toFixed(2)}` : '—'}</div>
                    </div>
                    <div>
                      <div className="text-zinc-500 text-[9px]">TEMP</div>
                      <div className="text-zinc-200">{typeof s.temperature_c?.value === 'number' ? `${s.temperature_c.value.toFixed(1)}°` : '—'}</div>
                    </div>
                    <div>
                      <div className="text-zinc-500 text-[9px]">CURR</div>
                      <div className="text-zinc-200">{typeof s.current_amps?.value === 'number' ? `${s.current_amps.value.toFixed(2)}A` : '—'}</div>
                    </div>
                  </div>
                </div>
              )
            })}
        </div>
      ) : (
        <div className="space-y-4">
          {/* Selected Asset Status & Protection Banner */}
          {selectedAsset && (
            <div className={`bg-[#111113] border rounded-2xl p-4 flex flex-wrap justify-between items-center gap-4 ${
              selectedAsset.protected_stopped ? 'border-red-500/70' : 'border-[#27272A]'
            }`}>
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono font-bold text-[#FAFAFA]">{selectedAssetId}</span>
                  <span className="text-sm text-zinc-200 font-semibold">{selectedAsset.name}</span>
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-[#09090B] border border-[#27272A] text-zinc-300">
                    Drive: {selectedAsset.drive_subcomponent}
                  </span>
                </div>
                <div className="text-xs font-mono text-zinc-400">
                  Health: <strong className="text-[#FAFAFA]">{typeof selectedAsset.health_score === 'number' ? `${selectedAsset.health_score.toFixed(2)}%` : '—'}</strong>
                  {' · '}Operating: <strong>{selectedAsset.cumulative_operating_s ?? 0}s</strong>
                  {' · '}Cycles: <strong>{selectedAsset.start_stop_cycles ?? 0}</strong>
                  {' · '}CAD Subcomponents: <strong>{selectedDef?.cad_component_ids?.length ?? selectedAsset.cad_component_ids?.length ?? 0}</strong>
                </div>
                {selectedAsset.diagnosis && (
                  <div className="text-xs text-red-300 font-mono mt-1">
                    Diagnosis: {selectedAsset.diagnosis} | Recovery: {selectedAsset.recommended_recovery}
                  </div>
                )}
              </div>

              {selectedAsset.protected_stopped && canApproveRestart && (
                <button
                  onClick={() => approveRestart(selectedAssetId)}
                  className="px-4 py-2 rounded-xl bg-[#FAFAFA] hover:bg-white text-[#09090B] font-bold text-xs transition"
                >
                  Approve Machine Restart
                </button>
              )}
            </div>
          )}

          {/* Unified 2-Column Side-by-Side Telemetry Graphs Grid (Standardized Blue + Orange/Red Thresholds) */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 items-stretch">
            {(sensorFilter === 'all_primary' || sensorFilter === 'vibration_mms') &&
              renderMetricGraph('VIBRATION', 'vibration_mms', vibSig, 'mm/s', 'gradVib')}
            {(sensorFilter === 'all_primary' || sensorFilter === 'temperature_c') &&
              renderMetricGraph('TEMPERATURE', 'temperature_c', tempSig, '°C', 'gradTemp')}
            {(sensorFilter === 'all_primary' || sensorFilter === 'current_amps') &&
              renderMetricGraph('CURRENT', 'current_amps', currSig, 'A', 'gradCurr')}
            {(sensorFilter === 'conveyor_speed' ||
              (sensorFilter === 'all_primary' && (sigs.conveyor_speed !== undefined || chartSeries.some(p => p.conveyor_speed !== null)))) &&
              renderMetricGraph('CONVEYOR SPEED', 'conveyor_speed', sigs.conveyor_speed, 'mm/s', 'gradSpd')}
            {(sensorFilter === 'hopper_fill_pct' ||
              (sensorFilter === 'all_primary' && (sigs.hopper_fill_pct !== undefined || chartSeries.some(p => p.hopper_fill_pct !== null)))) &&
              renderMetricGraph('HOPPER LEVEL', 'hopper_fill_pct', sigs.hopper_fill_pct, '%', 'gradHop')}
            {sensorFilter === 'all_primary' &&
              (sigs.dispenser_rate !== undefined || chartSeries.some(p => p.dispenser_rate !== null)) &&
              renderMetricGraph('DISPENSER RATE', 'dispenser_rate', sigs.dispenser_rate, 'b/s', 'gradDisp')}
          </div>

          {/* Supporting Virtual Sensors Grid for Selected Asset */}
          {selectedAsset?.signals && (
            <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-4">
              <div className="text-xs font-semibold uppercase tracking-wider text-zinc-400 mb-3">
                Supporting Virtual Sensors — {selectedAssetId} (SIMULATED)
              </div>
              <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-xs font-mono">
                {Object.entries(selectedAsset.signals)
                  .filter(([k]) => !['vibration_mms', 'temperature_c', 'current_amps', 'health_score'].includes(k))
                  .map(([sigName, sobj]: [string, any]) => (
                    <div key={sigName} className="bg-[#09090B] border border-[#27272A] rounded-xl p-2.5">
                      <div className="text-[10px] text-zinc-500 uppercase truncate">{sigName}</div>
                      <div className="text-sm font-bold text-[#FAFAFA] mt-1">
                        {sobj?.value !== null && sobj?.value !== undefined ? String(sobj.value) : 'MISSING'}
                        {sobj?.unit && sobj?.value !== null ? ` ${sobj.unit}` : ''}
                      </div>
                      <div className="text-[9px] text-zinc-500 mt-0.5">{sobj?.quality || 'MISSING'}</div>
                    </div>
                  ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
