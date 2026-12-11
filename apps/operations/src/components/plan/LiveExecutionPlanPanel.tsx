import {
  ExecutionFeedEvent,
  ExecutionOrderView,
  ExecutionPipelineState,
} from '../../utils/executionPlan'

interface LiveExecutionPlanPanelProps {
  activeOrders: ExecutionOrderView[]
  feedEvents: ExecutionFeedEvent[]
  pipeline?: ExecutionPipelineState | null
  onViewAllOrders?: () => void
}

export default function LiveExecutionPlanPanel({
  activeOrders,
  feedEvents,
  pipeline,
  onViewAllOrders,
}: LiveExecutionPlanPanelProps) {
  return (
    <div className="bg-[#111113] border border-[#27272A] rounded-2xl flex flex-col h-[500px] lg:h-[540px] overflow-hidden">
      {/* Header */}
      <div className="px-5 py-4 border-b border-[#27272A] flex items-center justify-between gap-3 shrink-0">
        <div className="min-w-0">
          <div className="flex items-center gap-2.5">
            <span className="w-2 h-2 rounded-full bg-[#FAFAFA]" />
            <h2 className="text-sm font-bold text-[#FAFAFA] truncate">Live Execution Plan</h2>
            <span className="text-[10px] font-mono px-2.5 py-0.5 rounded-full bg-[#09090B] border border-[#27272A] text-zinc-300">
              {activeOrders.length} executing
            </span>
          </div>
        </div>
        {onViewAllOrders && (
          <button
            type="button"
            onClick={onViewAllOrders}
            className="text-[10px] font-mono uppercase tracking-wider text-zinc-400 hover:text-[#FAFAFA] font-semibold shrink-0 transition"
          >
            Orders Tab →
          </button>
        )}
      </div>

      {/* Active Executing Orders & Assigned Lines */}
      <div className="p-4 border-b border-[#27272A] space-y-3 overflow-y-auto max-h-[245px] shrink-0">
        <div className="flex items-center justify-between text-[10px] font-mono uppercase tracking-wider text-zinc-400">
          <span>Active Line Execution</span>
        </div>

        {activeOrders.length === 0 ? (
          <div className="bg-[#09090B] border border-[#27272A] rounded-xl p-5 text-center text-xs font-mono text-zinc-500 space-y-1.5">
            {pipeline?.stage === 'TWIN_SIMULATING' ? (
              <>
                <div className="text-cyan-300 font-semibold">
                  Stage 1 · Trial {pipeline.candidate_index ?? 1}/{pipeline.candidate_total ?? 2} (
                  {pipeline.active_candidate === 'RL_AGENT' ? 'RL Agent' : 'Rule-Based Agent'}):{' '}
                  {pipeline.candidate_progress_pct ?? pipeline.twin_progress_pct}%
                </div>
                <div className="text-zinc-400">
                  Digital Twin testing batch ({pipeline.twin_progress_pct}% overall) — Production held.
                </div>
              </>
            ) : pipeline?.stage === 'AGENT_EVALUATING' ? (
              <div className="text-amber-300">
                Stage 2: Main Agent comparing both Twin trials ({pipeline.evaluation?.selected_plan_summary || 'scoring'}) — Production held.
              </div>
            ) : (
              <div>No orders currently executing. Active line assignments and progress appear here.</div>
            )}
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
                    <span className="font-bold text-[#FAFAFA] truncate">Order {ord.shortId}</span>
                    {ord.orderType === 'rush' && (
                      <span className="text-[9px] px-1.5 py-0.5 rounded bg-[#1C1C20] text-zinc-200 border border-[#3F3F46] uppercase font-bold">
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
                        ? 'bg-[#1C1C20] border-[#3F3F46] text-zinc-100'
                        : 'bg-zinc-900 border-[#27272A] text-zinc-400'
                    }`}
                  >
                    {ord.assignedLine ? `Line ${ord.assignedLine}` : 'Dispatching'}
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
                        : 'bg-[#FAFAFA]'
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

      {/* Live Execution & Line-Shift Feed */}
      <div className="flex-1 min-h-0 flex flex-col p-4 overflow-hidden">
        <div className="text-[10px] font-mono uppercase tracking-wider text-zinc-400 mb-2.5 shrink-0">
          Execution &amp; Line-Shift Feed
        </div>
        <div className="flex-1 overflow-y-auto space-y-2 pr-1">
          {feedEvents.length === 0 ? (
            <div className="text-xs font-mono text-zinc-500 py-8 text-center bg-[#09090B] border border-[#27272A] rounded-xl">
              Awaiting live line assignments, mid-order line shifts, and fault handoffs…
            </div>
          ) : (
            feedEvents.map((ev) => {
              const badgeCls =
                ev.kind === 'line_switch'
                  ? ev.reason?.toLowerCase().includes('fault')
                    ? 'bg-amber-500/20 text-amber-300 border-amber-500/40'
                    : 'bg-[#1C1C20] text-zinc-200 border-[#3F3F46]'
                  : ev.kind === 'fault'
                  ? 'bg-red-500/20 text-red-300 border-red-500/40'
                  : 'bg-[#1C1C20] text-zinc-200 border-[#3F3F46]'

              const label =
                ev.kind === 'line_switch'
                  ? 'SHIFT'
                  : ev.kind === 'fault'
                  ? 'FAULT'
                  : 'ASSIGN'

              return (
                <div
                  key={ev.id}
                  className={`px-3 py-2.5 rounded-xl border text-[11px] font-mono flex items-start gap-2.5 ${
                    ev.kind === 'line_switch' && ev.reason?.toLowerCase().includes('fault')
                      ? 'bg-[#141417] border-amber-500/35'
                      : ev.kind === 'line_switch'
                      ? 'bg-[#141417] border-[#3F3F46]'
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
