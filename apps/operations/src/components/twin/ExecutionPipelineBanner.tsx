import { CandidateRunSummary, ExecutionPipelineState, shortOrderLabel } from '../../utils/executionPlan'

interface ExecutionPipelineBannerProps {
  pipeline: ExecutionPipelineState
  systemRunning: boolean
}

export default function ExecutionPipelineBanner({
  pipeline,
  systemRunning,
}: ExecutionPipelineBannerProps) {
  const {
    stage,
    active_model,
    order_ids,
    active_candidate,
    candidate_index,
    candidate_total = 2,
    candidate_progress_pct = 0,
    twin_progress_pct,
    candidate_runs = [],
    production_progress_pct,
    evaluation,
    queued_batches_count,
  } = pipeline

  const isTwinStage = stage === 'TWIN_SIMULATING'
  const isEvalStage = stage === 'AGENT_EVALUATING'
  const isProdStage = stage === 'PRODUCTION_EXECUTING'

  const twinDone = isEvalStage || isProdStage
  const evalDone = isProdStage

  const selAgentLower = String(evaluation?.selected_agent || '').toLowerCase()
  const rlIsWinner = selAgentLower.includes('rl')
  const ruleIsWinner = selAgentLower.includes('rule')
  const selectedLabel = !evaluation
    ? null
    : rlIsWinner
    ? 'RL Agent'
    : ruleIsWinner
    ? 'Rule-Based Agent'
    : 'Deferred'

  const prodExecutingLabel = rlIsWinner
    ? 'Executing Approved RL Plan'
    : ruleIsWinner
    ? 'Executing Approved Rule-Based Plan'
    : 'Executing Approved Plan'

  const trialRows: CandidateRunSummary[] =
    candidate_runs.length > 0
      ? candidate_runs
      : [
          {
            agent: 'RULE_BASED',
            label: 'Rule-Based Agent',
            status: isTwinStage
              ? active_candidate === 'RL_AGENT' || candidate_index === 2
                ? 'COMPLETED'
                : 'SIMULATING'
              : twinDone
              ? 'COMPLETED'
              : 'PENDING',
            score: evaluation?.rule_based_score ?? null,
            projected_makespan_s: evaluation?.rule_based_makespan_s ?? null,
          },
          {
            agent: 'RL_AGENT',
            label: 'RL Agent',
            status: isTwinStage
              ? active_candidate === 'RL_AGENT' || candidate_index === 2
                ? 'SIMULATING'
                : 'PENDING'
              : twinDone
              ? 'COMPLETED'
              : 'PENDING',
            score: evaluation?.rl_score ?? null,
            projected_makespan_s: evaluation?.rl_makespan_s ?? null,
          },
        ]

  return (
    <section
      aria-label="Closed-Loop Digital Twin Execution Pipeline"
      className="bg-[#111113] border border-[#27272A] rounded-2xl p-4 sm:p-5 space-y-4"
    >
      {/* Top Status Strip */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <span
            className={`w-2 h-2 rounded-full ${
              isTwinStage
                ? 'bg-cyan-400 animate-pulse'
                : isEvalStage
                ? 'bg-amber-400 animate-pulse'
                : isProdStage
                ? 'bg-green-400 animate-pulse'
                : systemRunning
                ? 'bg-[#FAFAFA]'
                : 'bg-zinc-600'
            }`}
          />
          <h2 className="text-xs sm:text-sm font-bold tracking-wide text-[#FAFAFA] uppercase font-mono">
            Closed-Loop Digital Twin Gate
          </h2>
          <span className="text-[10px] font-mono px-2.5 py-0.5 rounded-full bg-[#09090B] border border-[#27272A] text-zinc-300">
            Active Model:{' '}
            <strong
              className={
                active_model === 'DIGITAL_TWIN'
                  ? 'text-cyan-300'
                  : active_model === 'PRODUCTION'
                  ? 'text-green-400'
                  : 'text-zinc-400'
              }
            >
              {active_model}
            </strong>
          </span>
          {order_ids.length > 0 && (
            <span className="text-[10px] font-mono px-2.5 py-0.5 rounded-full bg-[#09090B] border border-[#27272A] text-zinc-300">
              Batch: {order_ids.map(shortOrderLabel).join(', ')}
            </span>
          )}
          {(queued_batches_count ?? 0) > 0 && (
            <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-[#1C1C20] border border-[#3F3F46] text-zinc-300">
              Queued: {queued_batches_count}
            </span>
          )}
        </div>

        <div className="text-[11px] font-mono text-zinc-400">
          {stage === 'IDLE'
            ? systemRunning
              ? 'Sequential Gate Ready · Twin tests Rule-Based & RL before Production dispatches'
              : 'System Standby'
            : stage === 'TWIN_SIMULATING'
            ? `Production held while Digital Twin runs Trial ${candidate_index ?? 1}/${candidate_total} (${
                active_candidate === 'RL_AGENT' ? 'RL Agent' : 'Rule-Based'
              })`
            : stage === 'AGENT_EVALUATING'
            ? 'Both Twin trials complete · Main Agent comparing candidates before physical release'
            : `${prodExecutingLabel} on Physical Production Floor (Twin on standby)`}
        </div>
      </div>

      {/* 3-Step Horizontal Pipeline Cards */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-3.5 items-stretch">
        {/* Step 1: Digital Twin Simulation (2 Sequential Trials) */}
        <div
          className={`rounded-xl border p-3.5 flex flex-col justify-between gap-2.5 transition ${
            isTwinStage
              ? 'bg-cyan-950/20 border-cyan-500/60'
              : twinDone
              ? 'bg-[#09090B] border-cyan-500/30'
              : 'bg-[#09090B] border-[#27272A]'
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span
                className={`w-5 h-5 rounded-full text-[10px] font-mono font-bold flex items-center justify-center border ${
                  isTwinStage
                    ? 'bg-cyan-500/20 border-cyan-400 text-cyan-200'
                    : twinDone
                    ? 'bg-cyan-500/15 border-cyan-500/50 text-cyan-300'
                    : 'bg-[#111113] border-[#27272A] text-zinc-400'
                }`}
              >
                {twinDone ? '✓' : '1'}
              </span>
              <div>
                <div className="text-xs font-bold text-[#FAFAFA]">1. Digital Twin Simulation</div>
                <div className="text-[10px] font-mono text-zinc-400">
                  Sequential 2-plan test ({isTwinStage ? `Trial ${candidate_index ?? 1}/${candidate_total}` : 'Rule-Based + RL'})
                </div>
              </div>
            </div>
            <span
              className={`text-[10px] font-mono px-2 py-0.5 rounded-full border font-semibold ${
                isTwinStage
                  ? 'bg-cyan-500/20 border-cyan-400/60 text-cyan-200'
                  : twinDone
                  ? 'bg-cyan-950/40 border-cyan-500/30 text-cyan-300'
                  : 'bg-[#111113] border-[#27272A] text-zinc-500'
              }`}
            >
              {isTwinStage ? `${twin_progress_pct}%` : twinDone ? 'VERIFIED' : 'IDLE'}
            </span>
          </div>

          {/* Inline Trial 1/2 & Trial 2/2 Indicators */}
          <div className="space-y-1.5">
            {trialRows.map((run, idx) => {
              const trialNum = idx + 1
              const shortName = run.agent === 'RL_AGENT' ? 'RL Agent' : 'Rule-Based'
              const isSim = isTwinStage && run.status === 'SIMULATING'
              const isDone = run.status === 'COMPLETED' || twinDone
              return (
                <div
                  key={run.agent || idx}
                  className={`flex items-center justify-between gap-2 px-2.5 py-1 rounded-lg border text-[10px] font-mono ${
                    isSim
                      ? 'bg-cyan-950/40 border-cyan-500/50 text-cyan-100'
                      : isDone
                      ? 'bg-[#111113] border-[#27272A] text-zinc-300'
                      : 'bg-[#09090B] border-[#1F1F23] text-zinc-500'
                  }`}
                >
                  <span className="font-semibold truncate">
                    Trial {trialNum}/{trialRows.length}: {shortName}
                  </span>
                  <span className="shrink-0">
                    {isSim
                      ? `Simulating... ${candidate_progress_pct}%`
                      : isDone
                      ? `Done${
                          run.projected_makespan_s != null ? ` · ${Number(run.projected_makespan_s).toFixed(1)}s` : ''
                        }${run.score != null ? ` · ${Number(run.score).toFixed(1)}` : ''}`
                      : stage === 'IDLE'
                      ? 'Idle'
                      : 'Queued'}
                  </span>
                </div>
              )
            })}
          </div>

          <div className="w-full bg-[#18181B] rounded-full h-1.5 overflow-hidden">
            <div
              className={`h-1.5 rounded-full transition-all duration-150 ${
                isTwinStage
                  ? 'bg-cyan-400'
                  : twinDone
                  ? 'bg-cyan-500/70'
                  : 'bg-zinc-700'
              }`}
              style={{ width: `${isTwinStage ? twin_progress_pct : twinDone ? 100 : 0}%` }}
            />
          </div>
        </div>

        {/* Step 2: Main Agent Evaluation (Side-by-Side Comparison + Winner Badge) */}
        <div
          className={`rounded-xl border p-3.5 flex flex-col justify-between gap-2 transition ${
            isEvalStage
              ? 'bg-amber-950/20 border-amber-400/60'
              : evalDone
              ? 'bg-[#09090B] border-[#3F3F46]'
              : 'bg-[#09090B] border-[#27272A]'
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <span
                className={`w-5 h-5 rounded-full text-[10px] font-mono font-bold flex items-center justify-center border shrink-0 ${
                  isEvalStage
                    ? 'bg-amber-500/20 border-amber-400 text-amber-200'
                    : evalDone
                    ? 'bg-[#1C1C20] border-[#3F3F46] text-[#FAFAFA]'
                    : 'bg-[#111113] border-[#27272A] text-zinc-400'
                }`}
              >
                {evalDone ? '✓' : '2'}
              </span>
              <div className="min-w-0">
                <div className="text-xs font-bold text-[#FAFAFA] truncate">2. Main Agent Evaluation</div>
                <div className="text-[10px] font-mono text-zinc-400 truncate">
                  {evaluation?.selected_plan_summary || 'Side-by-side Twin trial comparison'}
                </div>
              </div>
            </div>
            {selectedLabel && (isEvalStage || isProdStage) ? (
              <span
                className={`text-[10px] font-mono px-2 py-0.5 rounded-full border font-semibold shrink-0 ${
                  isEvalStage
                    ? 'bg-amber-500/20 border-amber-400/60 text-amber-200'
                    : 'bg-[#FAFAFA] border-[#FAFAFA] text-[#09090B]'
                }`}
              >
                Winner: {selectedLabel}
              </span>
            ) : (
              <span className="text-[10px] font-mono px-2 py-0.5 rounded-full border bg-[#111113] border-[#27272A] text-zinc-500 shrink-0">
                STANDBY
              </span>
            )}
          </div>

          {evaluation && (isEvalStage || isProdStage) ? (
            <div className="space-y-1.5 pt-1 border-t border-[#222226]">
              <div className="grid grid-cols-2 gap-2 text-[10px] font-mono">
                <div
                  className={`px-2 py-1 rounded-lg border ${
                    ruleIsWinner
                      ? 'bg-[#1C1C20] border-[#FAFAFA]/50 text-[#FAFAFA]'
                      : 'bg-[#09090B] border-[#222226] text-zinc-400'
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span>Rule-Based</span>
                    {ruleIsWinner && (
                      <span className="text-[8px] px-1 py-0.2 rounded bg-[#FAFAFA] text-[#09090B] font-bold">
                        WINNER
                      </span>
                    )}
                  </div>
                  <div className="text-xs font-bold text-[#FAFAFA] mt-0.5">
                    {evaluation.rule_based_score != null ? Number(evaluation.rule_based_score).toFixed(1) : '—'}
                    <span className="text-[9px] font-normal text-zinc-400 ml-1">
                      {evaluation.rule_based_makespan_s != null
                        ? `(${Number(evaluation.rule_based_makespan_s).toFixed(1)}s)`
                        : ''}
                    </span>
                  </div>
                </div>

                <div
                  className={`px-2 py-1 rounded-lg border ${
                    rlIsWinner
                      ? 'bg-[#1C1C20] border-[#FAFAFA]/50 text-[#FAFAFA]'
                      : 'bg-[#09090B] border-[#222226] text-zinc-400'
                  }`}
                >
                  <div className="flex items-center justify-between gap-1">
                    <span>RL Agent</span>
                    {rlIsWinner && (
                      <span className="text-[8px] px-1 py-0.2 rounded bg-[#FAFAFA] text-[#09090B] font-bold">
                        WINNER
                      </span>
                    )}
                  </div>
                  <div className="text-xs font-bold text-[#FAFAFA] mt-0.5">
                    {evaluation.rl_score != null ? Number(evaluation.rl_score).toFixed(1) : '—'}
                    <span className="text-[9px] font-normal text-zinc-400 ml-1">
                      {evaluation.rl_makespan_s != null
                        ? `(${Number(evaluation.rl_makespan_s).toFixed(1)}s)`
                        : ''}
                    </span>
                  </div>
                </div>
              </div>
              <div className="text-[10px] font-mono text-zinc-400 truncate" title={evaluation.decision_reason || ''}>
                {evaluation.decision_reason || evaluation.health_risk_notes || ''}
              </div>
            </div>
          ) : (
            <div className="text-[10px] font-mono text-zinc-500 pt-1 border-t border-[#222226]">
              Awaiting both Digital Twin trials (1/2 &amp; 2/2)…
            </div>
          )}
        </div>

        {/* Step 3: Production Execution */}
        <div
          className={`rounded-xl border p-3.5 flex flex-col justify-between gap-2.5 transition ${
            isProdStage
              ? 'bg-green-950/20 border-green-500/60'
              : isTwinStage || isEvalStage
              ? 'bg-[#09090B] border-amber-500/30'
              : 'bg-[#09090B] border-[#27272A]'
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <span
                className={`w-5 h-5 rounded-full text-[10px] font-mono font-bold flex items-center justify-center border shrink-0 ${
                  isProdStage
                    ? 'bg-green-500/20 border-green-400 text-green-300'
                    : isTwinStage || isEvalStage
                    ? 'bg-amber-500/15 border-amber-500/40 text-amber-300'
                    : 'bg-[#111113] border-[#27272A] text-zinc-400'
                }`}
              >
                3
              </span>
              <div className="min-w-0">
                <div className="text-xs font-bold text-[#FAFAFA] truncate">3. Production Execution</div>
                <div className="text-[10px] font-mono text-zinc-400 truncate">
                  {isProdStage ? prodExecutingLabel : 'Physical floor execution (winner only)'}
                </div>
              </div>
            </div>
            <span
              className={`text-[10px] font-mono px-2 py-0.5 rounded-full border font-semibold shrink-0 ${
                isProdStage
                  ? 'bg-green-500/20 border-green-500/60 text-green-300'
                  : isTwinStage || isEvalStage
                  ? 'bg-amber-950/40 border-amber-500/40 text-amber-300'
                  : 'bg-[#111113] border-[#27272A] text-zinc-500'
              }`}
            >
              {isProdStage
                ? `EXECUTING ${production_progress_pct ?? 0}%`
                : isTwinStage || isEvalStage
                ? 'HOLDING'
                : 'IDLE'}
            </span>
          </div>

          <div className="w-full bg-[#18181B] rounded-full h-1.5 overflow-hidden">
            <div
              className={`h-1.5 rounded-full transition-all duration-150 ${
                isProdStage ? 'bg-green-400' : 'bg-zinc-700'
              }`}
              style={{ width: `${isProdStage ? production_progress_pct ?? 0 : 0}%` }}
            />
          </div>
        </div>
      </div>
    </section>
  )
}
