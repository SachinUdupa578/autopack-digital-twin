import {
  ExecutionFeedEvent,
  ExecutionOrderView,
} from '../../utils/executionPlan'

interface LiveExecutionPlanPanelProps {
  activeOrders: ExecutionOrderView[]
  feedEvents: ExecutionFeedEvent[]
  onViewAllOrders?: () => void
}

export default function LiveExecutionPlanPanel({
  activeOrders,
  feedEvents,
  onViewAllOrders,
}: LiveExecutionPlanPanelProps) {
  return (
    <div className="bg-[#111113] border border-[#27272A] rounded-2xl flex flex-col h-[500px] lg:h-[540px] overflow-hidden">
      {/* Header */}
      <div className="px-5 py-4 border-b border-[#27272A] flex items-center justify-between gap-3 shrink-0">
        <div className="min-w-0">
          <div className="flex items-center gap-2.5">
            <span className="w-2.5 h-2.5 rounded-full bg-orange-500" />
            <h2 className="text-sm font-bold text-white truncate">Live Execution Plan</h2>
            <span className="text-[10px] font-mono px-2.5 py-0.5 rounded-full bg-[#09090B] border border-[#27272A] text-zinc-300">
              {activeOrders.length} active
            </span>
          </div>
        </div>
      </div>

      {/* Active Orders & Assigned Lines */}
      <div className="p-4 border-b border-[#27272A] space-y-3 overflow-y-auto max-h-[245px] shrink-0">
        <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-zinc-400">
          <span>Active Order Routing</span>
          {onViewAllOrders && (
            <button
              type="button"
              onClick={onViewAllOrders}
              className="text-orange-400 hover:text-orange-300 font-semibold"
            >
              View Ledger →
            </button>
          )}
        </div>

        {activeOrders.length === 0 ? (
          <div className="bg-[#09090B] border border-[#27272A] rounded-xl p-5 text-center text-xs font-mono text-zinc-500">
            No active orders in production. Orders appear here upon dispatch.
          </div>
        ) : (
          <div className="space-y-2.5">
            {activeOrders.map((ord) => (
              <div
                key={ord.orderId}
                className="bg-[#09090B] border border-[#27272A] rounded-xl p-3 space-y-2"
              >
                <div className="flex items-center justify-between gap-2 text-xs font-mono">
                  <div className="flex items-center gap-2 min-w-0">
                    <span className="font-bold text-white truncate">Order {ord.shortId}</span>
                    {ord.orderType === 'rush' && (
                      <span className="text-[9px] px-1.5 py-0.5 rounded bg-orange-500/20 text-orange-300 border border-orange-500/40 uppercase font-bold">
                        RUSH
                      </span>
                    )}
                    {ord.boxId && (
                      <span className="text-[10px] text-zinc-400">{ord.boxId}</span>
                    )}
                  </div>

                  <span
                    className={`px-2.5 py-0.5 rounded-full text-[10px] font-bold border shrink-0 ${
                      ord.isLineFaulted
                        ? 'bg-red-500/15 border-red-500/50 text-red-300'
                        : ord.assignedLine
                        ? 'bg-orange-500/15 border-orange-500/40 text-orange-300'
                        : 'bg-zinc-900 border-[#27272A] text-zinc-400'
                    }`}
                  >
                    {ord.assignedLine ? `Line ${ord.assignedLine}` : 'Queued'}
                  </span>
                </div>

                {/* Progress Bar */}
                <div className="w-full bg-zinc-900 rounded-full h-1.5 overflow-hidden">
                  <div
                    className={`h-1.5 rounded-full transition-all duration-300 ${
                      ord.isLineFaulted
                        ? 'bg-red-500'
                        : ord.progressPct >= 100
                        ? 'bg-green-500'
                        : 'bg-orange-500'
                    }`}
                    style={{ width: `${ord.progressPct}%` }}
                  />
                </div>

                <div className="flex items-center justify-between text-[10px] font-mono text-zinc-400">
                  <span>
                    {ord.filledBalls}/{ord.totalBalls} balls ({ord.progressPct}%)
                  </span>
                  <span className="text-zinc-500 truncate max-w-[160px]">
                    {ord.plannedLines.length > 1
                      ? `Plan: ${ord.plannedLines.map((l) => `L${l}`).join(' → ')}`
                      : ord.locationLabel}
                  </span>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Live Assignment & Mid-Order Line-Switch Event Feed */}
      <div className="flex-1 min-h-0 flex flex-col p-4 overflow-hidden">
        <div className="text-[10px] font-mono uppercase tracking-wider text-zinc-400 mb-2.5 shrink-0">
          Assignment &amp; Line-Switch Feed
        </div>
        <div className="flex-1 overflow-y-auto space-y-2 pr-1">
          {feedEvents.length === 0 ? (
            <div className="text-xs font-mono text-zinc-500 py-8 text-center bg-[#09090B] border border-[#27272A] rounded-xl">
              Awaiting assignments, reroutes, and mid-order line switches…
            </div>
          ) : (
            feedEvents.map((ev) => {
              const badgeCls =
                ev.kind === 'line_switch'
                  ? ev.reason?.toLowerCase().includes('fault')
                    ? 'bg-amber-500/20 text-amber-300 border-amber-500/40'
                    : 'bg-yellow-500/20 text-yellow-300 border-yellow-500/40'
                  : ev.kind === 'fault'
                  ? 'bg-red-500/20 text-red-300 border-red-500/40'
                  : ev.kind === 'completed'
                  ? 'bg-green-500/20 text-green-300 border-green-500/40'
                  : 'bg-orange-500/20 text-orange-300 border-orange-500/40'

              const label =
                ev.kind === 'line_switch'
                  ? 'SWITCH'
                  : ev.kind === 'fault'
                  ? 'FAULT'
                  : ev.kind === 'completed'
                  ? 'DONE'
                  : 'ASSIGN'

              return (
                <div
                  key={ev.id}
                  className={`px-3 py-2.5 rounded-xl border text-[11px] font-mono flex items-start gap-2.5 ${
                    ev.kind === 'line_switch'
                      ? 'bg-[#141417] border-amber-500/35'
                      : 'bg-[#09090B] border-[#27272A]'
                  }`}
                >
                  <span className={`px-1.5 py-0.5 rounded text-[9px] font-bold border shrink-0 mt-0.5 ${badgeCls}`}>
                    {label}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div className="text-zinc-100 leading-snug break-words">{ev.text}</div>
                    <div className="text-[9px] text-zinc-500 mt-1">
                      {new Date(ev.timestampMs).toLocaleTimeString([], {
                        hour12: false,
                        hour: '2-digit',
                        minute: '2-digit',
                        second: '2-digit',
                      })}
                    </div>
                  </div>
                </div>
              )
            })
          )}
        </div>
      </div>
    </div>
  )
}
