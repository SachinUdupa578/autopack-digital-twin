import { useEffect, useRef, useState } from 'react'

interface HeaderAlertsDropdownProps {
  alarms: any[]
  protectionStatus: any
  unacknowledgedCount: number
  canWriteOps: boolean
  audioEnabled: boolean
  audioMuted: boolean
  audioVolume: number
  onAckAlarm: (alarmId: string) => void
  onClearAlarm: (alarmId: string) => void
  onApproveRestart: (assetId: string) => void
  onToggleCritAudio: () => void
  onTestCritBeep: () => void
  onChangeCritVolume: (vol: number) => void
}

export default function HeaderAlertsDropdown({
  alarms,
  protectionStatus,
  unacknowledgedCount,
  canWriteOps,
  audioEnabled,
  audioMuted,
  audioVolume,
  onAckAlarm,
  onClearAlarm,
  onApproveRestart,
  onToggleCritAudio,
  onTestCritBeep,
  onChangeCritVolume,
}: HeaderAlertsDropdownProps) {
  const [open, setOpen] = useState(false)
  const [severityFilter, setSeverityFilter] = useState<'ALL' | 'CRITICAL' | 'WARN_ERR'>('ALL')
  const containerRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const handlePointerDown = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false)
      }
    }
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setOpen(false)
    }
    document.addEventListener('mousedown', handlePointerDown)
    window.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [open])

  const activeAlarms = alarms.filter((a) => a.state === 'ACTIVE')
  const hasCritical = activeAlarms.some((a) => a.severity === 'CRITICAL')
  const protectedAssets: any[] = protectionStatus?.protected_assets || []
  const totalBadge = unacknowledgedCount + protectedAssets.length

  const filteredAlarms = alarms.filter((a) => {
    if (severityFilter === 'CRITICAL') return a.severity === 'CRITICAL'
    if (severityFilter === 'WARN_ERR') return a.severity === 'WARNING' || a.severity === 'ERROR'
    return true
  })

  return (
    <div ref={containerRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-label={`Alerts (${totalBadge} active)`}
        aria-expanded={open}
        className={`relative px-2.5 py-1.5 rounded-lg border transition flex items-center gap-1.5 ${
          hasCritical
            ? 'bg-red-500/15 border-red-500/50 text-red-300'
            : totalBadge > 0
            ? 'bg-orange-500/15 border-orange-500/40 text-orange-300'
            : 'bg-[#111113] border-[#27272A] text-zinc-300 hover:text-[#FAFAFA] hover:bg-[#1C1C20] hover:border-[#3F3F46]'
        }`}
      >
        <svg className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            d="M15 17h5l-1.405-1.405A2.032 2.032 0 0118 14.158V11a6.002 6.002 0 00-4-5.659V5a2 2 0 10-4 0v.341C7.67 6.165 6 8.388 6 11v3.159c0 .538-.214 1.055-.595 1.436L4 17h5m6 0v1a3 3 0 11-6 0v-1m6 0H9"
          />
        </svg>
        <span className="hidden sm:inline text-[11px] font-mono font-semibold">Alerts</span>
        {totalBadge > 0 && (
          <span
            className={`px-1.5 py-0.2 rounded-full text-[10px] font-mono font-bold ${
              hasCritical ? 'bg-red-500 text-white' : 'bg-orange-500 text-black'
            }`}
          >
            {totalBadge}
          </span>
        )}
      </button>

      {open && (
        <div className="absolute right-0 mt-2 w-[360px] sm:w-[440px] max-h-[75vh] bg-[#111113] border border-[#27272A] rounded-2xl shadow-2xl z-50 flex flex-col overflow-hidden">
          {/* Popover Header */}
          <div className="px-4 py-3 border-b border-[#27272A] flex items-center justify-between gap-2">
            <div>
              <div className="text-xs font-bold text-white flex items-center gap-2">
                <span>Active Alerts &amp; Protection</span>
                {totalBadge > 0 && (
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-red-500/20 text-red-300 border border-red-500/40">
                    {totalBadge} active
                  </span>
                )}
              </div>
              <div className="text-[10px] font-mono text-zinc-500 mt-0.5">
                CRITICAL alarms play one 5s beep independently of Sim Audio
              </div>
            </div>
            <button
              type="button"
              onClick={() => setOpen(false)}
              className="w-7 h-7 rounded-lg border border-[#27272A] text-zinc-400 hover:text-white flex items-center justify-center text-xs"
              aria-label="Close alerts dropdown"
            >
              ✕
            </button>
          </div>

          {/* Critical Beep Controls + Filter */}
          <div className="px-4 py-2.5 border-b border-[#27272A] bg-[#09090B] flex flex-wrap items-center justify-between gap-2 text-[11px] font-mono">
            <div className="flex items-center gap-1">
              {(['ALL', 'CRITICAL', 'WARN_ERR'] as const).map((f) => (
                <button
                  key={f}
                  type="button"
                  onClick={() => setSeverityFilter(f)}
                  className={`px-2 py-1 rounded-md border transition ${
                    severityFilter === f
                      ? 'bg-[#FAFAFA] text-[#09090B] border-[#FAFAFA] font-semibold'
                      : 'bg-[#111113] text-zinc-400 border-[#27272A] hover:text-white hover:bg-[#1C1C20]'
                  }`}
                >
                  {f === 'WARN_ERR' ? 'WARN/ERR' : f}
                </button>
              ))}
            </div>

            <div className="flex items-center gap-1.5">
              <button
                type="button"
                onClick={onToggleCritAudio}
                className={`px-2 py-1 rounded-md border transition ${
                  audioEnabled && !audioMuted
                    ? 'bg-red-500/15 border-red-500/40 text-red-300'
                    : 'bg-[#111113] border-[#27272A] text-zinc-400 hover:text-white hover:bg-[#1C1C20]'
                }`}
              >
                {audioEnabled ? (audioMuted ? 'Crit Muted' : 'Crit Beep ON') : 'Enable Crit'}
              </button>
              <button
                type="button"
                onClick={onTestCritBeep}
                className="px-2 py-1 rounded-md border border-[#27272A] bg-[#111113] text-zinc-300 hover:text-white hover:border-[#3F3F46] hover:bg-[#1C1C20] transition"
                title="Test 5-second critical alarm beep"
              >
                Test
              </button>
              <input
                type="range"
                min={0.05}
                max={1}
                step={0.05}
                value={audioVolume}
                onChange={(e) => onChangeCritVolume(parseFloat(e.target.value))}
                className="w-12 accent-zinc-200"
                aria-label="Critical alarm volume"
              />
            </div>
          </div>

          {/* Scrollable Body */}
          <div className="flex-1 overflow-y-auto p-3 space-y-2.5">
            {protectedAssets.length > 0 && (
              <div className="bg-red-950/30 border border-red-500/40 rounded-xl p-3 space-y-2">
                <div className="text-[11px] font-mono font-bold text-red-300">
                  Protected Stops ({protectedAssets.length})
                </div>
                {protectedAssets.map((pa: any) => (
                  <div
                    key={pa.asset_id}
                    className="bg-[#09090B] border border-red-500/30 rounded-lg p-2.5 flex items-center justify-between gap-2 text-[11px] font-mono"
                  >
                    <div className="min-w-0">
                      <div className="font-bold text-white truncate">{pa.asset_id} · {pa.fault_state}</div>
                      <div className="text-red-300 truncate">{pa.protection_reason}</div>
                    </div>
                    {canWriteOps && (
                      <button
                        type="button"
                        onClick={() => onApproveRestart(pa.asset_id)}
                        className="px-2.5 py-1 rounded-lg bg-[#FAFAFA] hover:bg-white text-[#09090B] font-semibold shrink-0 transition"
                      >
                        Approve Restart
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}

            {filteredAlarms.length === 0 ? (
              <div className="py-10 text-center text-xs font-mono text-zinc-500">
                No warnings or critical alarms in this view. All 19 assets nominal.
              </div>
            ) : (
              filteredAlarms.map((alarm: any) => (
                <div
                  key={alarm.alarm_id}
                  className={`rounded-xl border p-3 space-y-1.5 ${
                    alarm.state === 'ACTIVE' && alarm.severity === 'CRITICAL'
                      ? 'bg-red-950/20 border-red-500/50'
                      : alarm.state === 'ACTIVE' && alarm.severity === 'ERROR'
                      ? 'bg-orange-950/20 border-orange-500/40'
                      : alarm.state === 'ACTIVE'
                      ? 'bg-yellow-950/15 border-yellow-500/40'
                      : 'bg-[#09090B] border-[#27272A] opacity-65'
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span
                        className={`text-[9px] font-mono font-bold uppercase px-1.5 py-0.5 rounded ${
                          alarm.severity === 'CRITICAL'
                            ? 'bg-red-500/20 text-red-300'
                            : alarm.severity === 'ERROR'
                            ? 'bg-orange-500/20 text-orange-300'
                            : 'bg-yellow-500/20 text-yellow-300'
                        }`}
                      >
                        {alarm.severity}
                      </span>
                      <span className="text-[11px] font-mono font-bold text-white">{alarm.alarm_type}</span>
                      <span className="text-[10px] font-mono text-zinc-400">{alarm.entity_id}</span>
                    </div>
                    <span className="text-[9px] font-mono px-1.5 py-0.5 rounded bg-[#09090B] border border-[#27272A] text-zinc-300">
                      {alarm.state}
                    </span>
                  </div>

                  <div className="text-xs text-zinc-200 leading-snug">{alarm.message}</div>

                  <div className="flex items-center justify-between gap-2 pt-1">
                    <span className="text-[10px] font-mono text-zinc-500">
                      {alarm.raised_at ? new Date(alarm.raised_at * 1000).toLocaleTimeString() : ''}
                    </span>
                    {canWriteOps && alarm.state !== 'CLEARED' && (
                      <div className="flex gap-1.5">
                        {alarm.state === 'ACTIVE' && (
                          <button
                            type="button"
                            onClick={() => onAckAlarm(alarm.alarm_id)}
                            className="px-2 py-0.5 text-[10px] font-mono rounded bg-[#1C1C20] border border-[#3F3F46] text-zinc-100 hover:bg-[#27272A] font-semibold transition"
                          >
                            ACK
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => onClearAlarm(alarm.alarm_id)}
                          className="px-2 py-0.5 text-[10px] font-mono rounded bg-[#09090B] border border-[#27272A] text-zinc-300 hover:text-white font-semibold"
                        >
                          CLEAR
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      )}
    </div>
  )
}
