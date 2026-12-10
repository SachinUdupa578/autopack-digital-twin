import { useEffect, useMemo, useState } from 'react'
import { apiFetch } from '../../api/client'

interface AgentsDashboardProps {
  userRole: string
  systemState: string
}

interface ScoreBreakdown {
  order_completion_score: number
  health_preservation_score: number
  final_score: number
  completion_fraction: number
  reference_batch_time_s: number
  predicted_batch_completion_time_s: number
  orders_per_second: number
  mean_affected_preservation: number
  worst_affected_preservation: number
  worst_asset_id?: string | null
  model_version: string
  weights_version: string
}

interface TwinReport {
  plan_id: string
  agent_type: string
  plan_signature: string
  is_safe: boolean
  is_feasible: boolean
  safety_violations: string[]
  predicted_makespan_s: number
  predicted_completion_pct: number
  predicted_on_time_orders: number
  predicted_orders_per_s: number
  score_breakdown: ScoreBreakdown
  asset_predictions?: Record<string, any>
}

export default function AgentsDashboard({ userRole, systemState }: AgentsDashboardProps) {
  const [overview, setOverview] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)
  const [unblockReason, setUnblockReason] = useState<Record<string, string>>({})
  const [busyAction, setBusyAction] = useState<string | null>(null)
  const [historyFilter, setHistoryFilter] = useState<string>('all')
  const [expandedDecisionId, setExpandedDecisionId] = useState<string | null>(null)
  const [expandedCandidate, setExpandedCandidate] = useState<Record<string, boolean>>({})

  const fetchOverview = async () => {
    try {
      const data = await apiFetch('/agents/overview')
      setOverview(data)
      setErrorMsg(null)
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed to fetch live agents telemetry')
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    fetchOverview()
    const timer = setInterval(fetchOverview, 2500)
    return () => clearInterval(timer)
  }, [])

  const handleTrainCandidate = async () => {
    setBusyAction('train')
    try {
      await apiFetch('/agents/rl/train', {
        method: 'POST',
        body: JSON.stringify({ n_episodes: 32, include_experience_replay: true }),
      })
      await fetchOverview()
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed to start RL training')
    } finally {
      setBusyAction(null)
    }
  }

  const handleUnblock = async (signature: string) => {
    const reason = (unblockReason[signature] || '').trim()
    if (reason.length < 4) {
      setErrorMsg('Admin unblock requires an explicit audit reason (at least 4 characters).')
      return
    }
    setBusyAction(signature)
    try {
      await apiFetch(`/agents/blocks/${encodeURIComponent(signature)}/unblock`, {
        method: 'POST',
        body: JSON.stringify({ reason }),
      })
      setUnblockReason((prev) => ({ ...prev, [signature]: '' }))
      await fetchOverview()
    } catch (err: any) {
      setErrorMsg(err?.message || 'Failed to unblock plan signature')
    } finally {
      setBusyAction(null)
    }
  }

  const handleRollback = async (version: string) => {
    setBusyAction(`rollback-${version}`)
    try {
      await apiFetch('/agents/rl/rollback', {
        method: 'POST',
        body: JSON.stringify({ target_version: version }),
      })
      await fetchOverview()
    } catch (err: any) {
      setErrorMsg(err?.message || 'Rollback failed')
    } finally {
      setBusyAction(null)
    }
  }

  const badgeClass = (status: string) => {
    if (status === 'EVALUATING_SANDBOX' || status === 'PLANNING') {
      return 'bg-[#1C1C20] text-[#FAFAFA] border-[#3F3F46]'
    }
    if (status === 'ACTIVE_WAITING' || status === 'COMMITTED') {
      return 'bg-green-500/15 text-green-300 border-green-500/40'
    }
    if (status === 'SAFE_DEFER' || status === 'DEFERRED') {
      return 'bg-yellow-500/15 text-yellow-300 border-yellow-500/40'
    }
    return 'bg-[#09090B] text-zinc-400 border-[#27272A]'
  }

  const decisions = overview?.recent_decisions || []
  const filteredDecisions = useMemo(() => {
    if (historyFilter === 'all') return decisions
    if (historyFilter === 'rule_based') return decisions.filter((d: any) => d.winning_agent === 'rule_based')
    if (historyFilter === 'rl_agent') return decisions.filter((d: any) => d.winning_agent === 'rl_agent')
    if (historyFilter === 'deferred') return decisions.filter((d: any) => !d.winning_agent)
    return decisions
  }, [decisions, historyFilter])

  if (loading && !overview) {
    return <div className="p-6 text-zinc-400 text-sm font-mono">Loading 3-agent telemetry…</div>
  }

  const latest = overview?.latest_comparison
  const agents = overview?.agents || []
  const blocks = overview?.blocks || []
  const rlReg = overview?.rl_registry
  const rlExp = overview?.rl_experience_summary

  return (
    <div className="space-y-6">
      {/* Header & Global Lifecycle Status (NO Start Agents Button) */}
      <div className="flex flex-wrap justify-between items-start gap-4">
        <div>
          <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-zinc-400">
            Autonomous Arbitration
          </span>
          <h1 className="text-2xl font-bold text-[#FAFAFA] mt-0.5">
            Scheduler &amp; AI Agent Comparison
          </h1>
          <p className="text-xs text-zinc-400 mt-1">
            Three AI agents activate automatically with global START SYSTEM: Rule-Based Agent, Masked PPO RL Agent, and Main Agent.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5 text-xs font-mono">
          <div className={`px-3 py-1.5 rounded-xl border ${badgeClass(overview?.coordinator_state || 'STOPPED')}`}>
            Coordinator: <span className="font-bold">{overview?.coordinator_state || 'STOPPED'}</span>
          </div>
          <div className="px-3 py-1.5 rounded-xl bg-[#111113] border border-[#27272A] text-zinc-300">
            60s Intake: <span className="text-[#FAFAFA] font-bold">{overview?.intake_window?.remaining_seconds ?? 60}s</span>
            {' · '}FIFO Queue: <span className="text-[#FAFAFA] font-bold">{overview?.fifo_queue_depth ?? 0}</span>
          </div>
        </div>
      </div>

      {errorMsg && (
        <div className="bg-red-950/50 border border-red-500/40 text-red-200 text-xs px-4 py-2.5 rounded-xl flex justify-between items-center">
          <span>{errorMsg}</span>
          <button onClick={() => setErrorMsg(null)} className="text-red-300 hover:text-white font-bold">
            Dismiss
          </button>
        </div>
      )}

      {systemState !== 'RUNNING' && (
        <div className="bg-yellow-950/25 border border-yellow-500/30 text-yellow-200 text-xs px-4 py-3 rounded-xl">
          System state is <strong>{systemState}</strong>. All three agents start automatically when an administrator triggers <strong>START SYSTEM</strong>.
        </div>
      )}

      {/* Three AI Agent Live Status Cards */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {agents.map((ag: any) => (
          <div key={ag.name} className="bg-[#111113] border border-[#27272A] rounded-2xl p-5 space-y-2.5">
            <div className="flex justify-between items-start gap-2">
              <h3 className="font-bold text-base text-white">{ag.name}</h3>
              <span className={`text-[10px] font-mono px-2.5 py-0.5 rounded-full border ${badgeClass(ag.status)}`}>
                {ag.status}
              </span>
            </div>
            <div className="text-xs text-zinc-400">{ag.role}</div>
            <div className="pt-2.5 border-t border-[#27272A] text-xs font-mono space-y-1">
              <div className="flex justify-between">
                <span className="text-zinc-500">Version</span>
                <span className="text-zinc-200">{ag.version}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-zinc-500">Last Batch</span>
                <span className="text-zinc-300">{ag.last_batch_id || 'Waiting'}</span>
              </div>
              {ag.last_score !== undefined && ag.last_score !== null && (
                <div className="flex justify-between">
                  <span className="text-zinc-500">Latest Score</span>
                  <span className="text-[#FAFAFA] font-bold">{Number(ag.last_score).toFixed(2)} / 100</span>
                </div>
              )}
              {ag.last_decision && (
                <div className="text-[11px] text-zinc-400 pt-1 leading-relaxed">{ag.last_decision}</div>
              )}
            </div>
          </div>
        ))}
      </div>

      {/* Latest Sequential Twin Sandbox Comparison */}
      <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-6 space-y-5">
        <div className="flex flex-wrap justify-between items-center gap-3">
          <div>
            <h2 className="font-bold text-lg text-white">Latest Sequential Twin Sandbox Evaluation</h2>
            <p className="text-xs text-zinc-400">
              Identical baseline snapshot → Candidate A sandbox → Reset sandbox → Candidate B sandbox. Scoring: 50% Order Completion Performance + 50% Health Preservation (faster makespan breaks ties).
            </p>
          </div>
          {latest?.winning_agent && (
            <div className="px-3.5 py-1.5 rounded-full bg-green-500/10 border border-green-500/30 text-xs font-mono text-green-300">
              Winner: <span className="font-bold">{latest.winning_agent}</span> · {latest.batch_id}
              {latest.tie_broken_by_time ? ' (Tie-break: Faster)' : ''}
            </div>
          )}
        </div>

        {!latest ? (
          <div className="text-xs text-zinc-500 py-10 text-center bg-[#09090B] rounded-2xl border border-[#27272A] font-mono">
            No frozen 60-second batches arbitrated yet. Place customer orders while RUNNING to inspect Rule-Based vs RL side-by-side plans.
          </div>
        ) : (
          <div className="space-y-4">
            <div className="bg-[#09090B] border border-[#27272A] rounded-xl p-3.5 text-xs text-zinc-300">
              <span className="text-zinc-400 font-mono uppercase text-[10px] mr-2">Main Agent Verdict:</span>
              {latest.decision_reason}
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {[
                { key: 'rule', label: 'Candidate A · Rule-Based Agent', report: latest.rule_report as TwinReport, plan: latest.rule_plan },
                { key: 'rl', label: 'Candidate B · RL Agent (Masked PPO)', report: latest.rl_report as TwinReport, plan: latest.rl_plan },
              ].map(({ key, label, report, plan }) => {
                const isWinner = latest.winning_plan_id === report?.plan_id
                const sb = report?.score_breakdown
                const showDetails = expandedCandidate[key] ?? true
                const assetPreds = Object.values((plan?.asset_predictions || report?.asset_predictions || {}) as Record<string, any>)
                return (
                  <div
                    key={key}
                    className={`rounded-2xl p-5 border space-y-4 ${
                      isWinner
                        ? 'border-green-500/40 bg-green-500/[0.04]'
                        : 'border-[#27272A] bg-[#09090B]'
                    }`}
                  >
                    <div className="flex flex-wrap justify-between items-center gap-2">
                      <span className="font-bold text-sm text-white">{label}</span>
                      <span
                        className={`text-[10px] font-mono px-2.5 py-0.5 rounded-full font-bold border ${
                          isWinner
                            ? 'bg-green-500/15 text-green-300 border-green-500/30'
                            : report?.is_safe
                            ? 'bg-zinc-900 text-zinc-300 border-[#27272A]'
                            : 'bg-red-500/15 text-red-300 border-red-500/30'
                        }`}
                      >
                        {isWinner ? 'WINNER COMMITTED' : report?.is_safe ? 'REJECTED (LOWER SCORE)' : 'SAFETY REJECTED'}
                      </span>
                    </div>

                    {sb && (
                      <div className="grid grid-cols-3 gap-2 text-center bg-[#111113] border border-[#27272A] p-3 rounded-xl text-xs font-mono">
                        <div>
                          <div className="text-zinc-500 text-[10px]">TIME PERF (0–100)</div>
                          <div className="text-zinc-100 font-bold mt-0.5">{sb.order_completion_score.toFixed(1)}</div>
                        </div>
                        <div>
                          <div className="text-zinc-500 text-[10px]">HEALTH PRES (0–100)</div>
                          <div className="text-green-300 font-bold mt-0.5">{sb.health_preservation_score.toFixed(1)}</div>
                        </div>
                        <div>
                          <div className="text-zinc-500 text-[10px]">FINAL (50/50)</div>
                          <div className="text-[#FAFAFA] font-bold mt-0.5">{sb.final_score.toFixed(2)}</div>
                        </div>
                      </div>
                    )}

                    <div className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-xs font-mono text-zinc-300">
                      <div className="flex justify-between">
                        <span className="text-zinc-500">Completion:</span>
                        <span>{report?.predicted_completion_pct}% ({report?.predicted_makespan_s?.toFixed(2)}s)</span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-zinc-500">Orders / sec:</span>
                        <span>{Number(report?.predicted_orders_per_s || sb?.orders_per_second || 0).toFixed(4)}</span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-zinc-500">Dispense Rate:</span>
                        <span>{plan?.speed_settings?.dispense_rate_balls_per_s ?? '—'} b/s</span>
                      </div>
                      <div className="flex justify-between">
                        <span className="text-zinc-500">Main Conveyor:</span>
                        <span>{plan?.speed_settings?.main_box_conveyor_mm_s ?? '—'} mm/s</span>
                      </div>
                      <div className="flex justify-between col-span-2">
                        <span className="text-zinc-500">Signature:</span>
                        <span className="text-zinc-400">{report?.plan_signature?.slice(0, 24)}…</span>
                      </div>
                    </div>

                    <div className="text-xs text-zinc-400 leading-relaxed">{plan?.reasoning}</div>

                    {report?.safety_violations?.length > 0 && (
                      <div className="text-xs text-red-300 bg-red-950/40 border border-red-500/30 rounded-xl p-2.5 font-mono">
                        Safety Violations: {report.safety_violations.join('; ')}
                      </div>
                    )}

                    <button
                      onClick={() => setExpandedCandidate((p) => ({ ...p, [key]: !showDetails }))}
                      className="text-[11px] font-mono text-zinc-300 hover:text-[#FAFAFA] transition"
                    >
                      {showDetails ? '▾ Hide Allocations, Box Routes & Machine Health Predictions' : '▸ Show Allocations, Box Routes & Machine Health Predictions'}
                    </button>

                    {showDetails && (
                      <div className="space-y-3 pt-2 border-t border-[#27272A] text-[11px] font-mono">
                        {/* Per-Order Line Allocations & Box Routes */}
                        <div>
                          <div className="text-zinc-500 uppercase text-[10px] mb-1.5">
                            Order Allocations &amp; Box Route Sequences ({plan?.allocations?.length || 0})
                          </div>
                          <div className="space-y-1.5 max-h-40 overflow-y-auto">
                            {(plan?.allocations || []).map((al: any) => (
                              <div key={al.order_id} className="bg-[#111113] border border-[#27272A] rounded-lg p-2 space-y-1">
                                <div className="flex justify-between text-white">
                                  <span>{al.order_id} → <strong>{al.box_id}</strong></span>
                                  <span className="text-zinc-200">Lines: [{(al.line_sequence || []).join(' → ')}]</span>
                                </div>
                                <div className="text-zinc-400">
                                  Feeds: {(al.feed_assignments || []).map((f: any) => `L${f.line}:${f.product}(${f.quantity})`).join(', ')}
                                </div>
                                <div className="text-zinc-500 truncate">
                                  Route: {(al.route_edges || []).join(' → ')}
                                </div>
                              </div>
                            ))}
                          </div>
                        </div>

                        {/* Machine-Level Health Predictions */}
                        {assetPreds.length > 0 && (
                          <div>
                            <div className="text-zinc-500 uppercase text-[10px] mb-1.5">
                              Predicted Machine Health &amp; Peak Signals ({assetPreds.length} assets)
                            </div>
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-1.5 max-h-36 overflow-y-auto">
                              {assetPreds.slice(0, 8).map((ap: any) => (
                                <div key={ap.asset_id} className="bg-[#111113] border border-[#27272A] rounded-lg px-2.5 py-1.5 flex justify-between">
                                  <span className="text-zinc-300 truncate">{ap.asset_id}</span>
                                  <span className={ap.violates_hard_limit ? 'text-red-400' : 'text-green-300'}>
                                    {Number(ap.predicted_end_health).toFixed(2)}% ({Number(ap.peak_temp_c).toFixed(1)}°C)
                                  </span>
                                </div>
                              ))}
                            </div>
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </div>
        )}
      </div>

      {/* RL Policy Training + Permanent Canonical Blockers */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-5 space-y-4">
          <div className="flex flex-wrap justify-between items-center gap-3">
            <div>
              <h3 className="font-bold text-white">RL Agent Policy &amp; Validation Gate</h3>
              <p className="text-xs text-zinc-400">{rlReg?.algorithm || 'Masked Actor-Critic PPO (NumPy + Gymnasium)'}</p>
            </div>
            {(userRole === 'operator' || userRole === 'admin') && (
              <button
                onClick={handleTrainCandidate}
                disabled={busyAction === 'train' || overview?.training_in_progress}
                className="px-3.5 py-1.5 bg-[#FAFAFA] hover:bg-white disabled:opacity-50 text-[#09090B] text-xs font-semibold rounded-xl transition"
              >
                {overview?.training_in_progress ? 'Training PPO…' : 'Train Candidate & Gate Promote'}
              </button>
            )}
          </div>

          <div className="grid grid-cols-3 gap-2 bg-[#09090B] border border-[#27272A] p-3 rounded-xl text-xs font-mono">
            <div>
              <div className="text-zinc-500 text-[10px]">ACTIVE VERSION</div>
              <div className="text-[#FAFAFA] font-bold truncate">{rlReg?.active_version || 'ppo-batch-v1.0.0'}</div>
            </div>
            <div>
              <div className="text-zinc-500 text-[10px]">HELD-OUT SCORE</div>
              <div className="text-white font-bold">{Number(rlReg?.eval_mean_score || 0).toFixed(2)}</div>
            </div>
            <div>
              <div className="text-zinc-500 text-[10px]">SAFETY PASS RATE</div>
              <div className="text-green-300 font-bold">{((rlReg?.eval_safety_rate || 0) * 100).toFixed(1)}%</div>
            </div>
          </div>

          <div className="flex gap-6 text-xs font-mono text-zinc-300">
            <div>
              Actual Production Exp:{' '}
              <span className="text-green-400 font-bold">{rlExp?.actual_production_count ?? 0}</span>
            </div>
            <div>
              Counterfactual Twin Exp:{' '}
              <span className="text-zinc-100 font-bold">{rlExp?.counterfactual_twin_count ?? 0}</span>
            </div>
          </div>

          {rlReg?.history?.length > 0 && (
            <div className="space-y-1.5 max-h-40 overflow-y-auto text-[11px] font-mono">
              {rlReg.history.slice().reverse().map((h: any, idx: number) => (
                <div key={`${h.model_version}-${idx}`} className="flex justify-between items-center bg-[#09090B] px-3 py-1.5 rounded-lg border border-[#27272A]">
                  <div>
                    <span className="text-white font-semibold">{h.model_version}</span>{' '}
                    <span className={h.status === 'promoted' ? 'text-green-400' : 'text-yellow-400'}>[{h.status}]</span>{' '}
                    <span className="text-zinc-400">score={h.candidate_val?.mean_score}</span>
                  </div>
                  {userRole === 'admin' && h.model_version !== rlReg.active_version && (
                    <button
                      onClick={() => handleRollback(h.model_version)}
                      disabled={busyAction === `rollback-${h.model_version}`}
                      className="text-zinc-300 hover:text-[#FAFAFA] underline transition"
                    >
                      Rollback
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Permanent Blockers */}
        <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-5 space-y-4">
          <div className="flex justify-between items-center gap-3">
            <div>
              <h3 className="font-bold text-white">Permanent Rejected-Plan Blockers</h3>
              <p className="text-xs text-zinc-400">
                Blocks materially equivalent rejected signatures permanently; admin audit unblock only.
              </p>
            </div>
            <span className="text-xs font-mono px-2.5 py-1 rounded-full bg-[#09090B] border border-[#27272A] text-zinc-200">
              Active: {blocks.filter((b: any) => !b.unblocked_at).length}
            </span>
          </div>

          <div className="space-y-2 max-h-60 overflow-y-auto">
            {blocks.length === 0 ? (
              <div className="text-xs text-zinc-500 py-6 text-center bg-[#09090B] rounded-xl border border-[#27272A]">
                No rejected signatures recorded yet.
              </div>
            ) : (
              blocks.slice(0, 15).map((b: any) => {
                const isActive = !b.unblocked_at
                return (
                  <div key={b.plan_signature} className="bg-[#09090B] border border-[#27272A] rounded-xl p-3 text-xs space-y-1.5">
                    <div className="flex justify-between items-center font-mono">
                      <span className="text-zinc-200">{b.plan_signature.slice(0, 18)}… ({b.batch_id})</span>
                      <span className={isActive ? 'text-red-400 font-bold' : 'text-green-400'}>
                        {isActive ? 'PERMANENT_BLOCK' : `UNBLOCKED by ${b.unblocked_by}`}
                      </span>
                    </div>
                    <div className="text-[11px] text-zinc-400">{b.reason}</div>
                    {!isActive && b.unblock_reason && (
                      <div className="text-[11px] text-green-300">Audit reason: {b.unblock_reason}</div>
                    )}
                    {isActive && userRole === 'admin' && (
                      <div className="flex gap-2 pt-1">
                        <input
                          type="text"
                          value={unblockReason[b.plan_signature] || ''}
                          onChange={(e) => setUnblockReason((prev) => ({ ...prev, [b.plan_signature]: e.target.value }))}
                          placeholder="Admin unblock audit reason..."
                          className="flex-1 bg-[#111113] border border-[#27272A] rounded-lg px-2.5 py-1 text-[11px] text-white focus:outline-none focus:border-zinc-400"
                        />
                        <button
                          onClick={() => handleUnblock(b.plan_signature)}
                          disabled={busyAction === b.plan_signature}
                          className="px-3 py-1 bg-[#FAFAFA] hover:bg-white text-[#09090B] font-semibold rounded-lg text-[11px] transition"
                        >
                          Admin Unblock
                        </button>
                      </div>
                    )}
                  </div>
                )
              })
            )}
          </div>
        </div>
      </div>

      {/* Expandable & Filterable Decision History */}
      <div className="bg-[#111113] border border-[#27272A] rounded-2xl p-5 space-y-4">
        <div className="flex flex-wrap justify-between items-center gap-3">
          <h3 className="font-bold text-white">Batch Arbitration History · Predicted vs Actual</h3>
          <div className="flex gap-1.5 text-xs font-mono">
            {[
              { id: 'all', label: 'All' },
              { id: 'rule_based', label: 'Rule-Based Won' },
              { id: 'rl_agent', label: 'RL Won' },
              { id: 'deferred', label: 'Deferred' },
            ].map((f) => (
              <button
                key={f.id}
                onClick={() => setHistoryFilter(f.id)}
                className={`px-3 py-1 rounded-full border transition ${
                  historyFilter === f.id
                    ? 'bg-[#FAFAFA] text-[#09090B] border-[#FAFAFA] font-semibold'
                    : 'bg-[#09090B] text-zinc-400 border-[#27272A] hover:text-white hover:bg-[#1C1C20]'
                }`}
              >
                {f.label}
              </button>
            ))}
          </div>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[#09090B] text-zinc-400 uppercase font-mono text-[10px] border-y border-[#27272A]">
              <tr>
                <th className="p-2.5">Batch ID</th>
                <th className="p-2.5">Winner</th>
                <th className="p-2.5">Rule Score</th>
                <th className="p-2.5">RL Score</th>
                <th className="p-2.5">Pred Makespan</th>
                <th className="p-2.5">Actual Makespan</th>
                <th className="p-2.5">Completion</th>
                <th className="p-2.5">Health Δ</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#222226] font-mono">
              {filteredDecisions.length === 0 ? (
                <tr>
                  <td colSpan={8} className="p-6 text-center text-zinc-500">
                    No matching batch decisions logged yet.
                  </td>
                </tr>
              ) : (
                filteredDecisions.map((d: any) => {
                  const isExp = expandedDecisionId === d.decision_id
                  return (
                    <>
                      <tr
                        key={d.decision_id}
                        onClick={() => setExpandedDecisionId(isExp ? null : d.decision_id)}
                        className="hover:bg-[#1C1C20]/60 cursor-pointer transition"
                      >
                        <td className="p-2.5 text-zinc-200">{d.batch_id}</td>
                        <td className="p-2.5 text-[#FAFAFA] font-bold">{d.winning_agent || 'DEFERRED'}</td>
                        <td className="p-2.5 text-zinc-200">{d.rule_plan_score !== null ? Number(d.rule_plan_score).toFixed(2) : '—'}</td>
                        <td className="p-2.5 text-green-300">{d.rl_plan_score !== null ? Number(d.rl_plan_score).toFixed(2) : '—'}</td>
                        <td className="p-2.5">{d.predicted_makespan_s != null ? `${Number(d.predicted_makespan_s).toFixed(2)}s` : '—'}</td>
                        <td className="p-2.5 text-zinc-300">{d.actual_makespan_s != null ? `${Number(d.actual_makespan_s).toFixed(2)}s` : 'Executing'}</td>
                        <td className="p-2.5">{d.actual_completion_pct != null ? `${Number(d.actual_completion_pct).toFixed(1)}%` : '—'}</td>
                        <td className="p-2.5">{d.actual_health_delta != null ? Number(d.actual_health_delta).toFixed(4) : '—'}</td>
                      </tr>
                      {isExp && (
                        <tr key={`${d.decision_id}-detail`} className="bg-[#09090B]">
                          <td colSpan={8} className="p-3 text-[11px] text-zinc-400 space-y-1">
                            <div>
                              <strong className="text-zinc-200">Decision Reason:</strong> {d.decision_reason}
                            </div>
                            <div>
                              <strong className="text-zinc-200">Winning Signature:</strong> {d.winning_signature || 'None'} ·{' '}
                              <strong className="text-zinc-200">Rejected Signature:</strong> {d.rejected_signature || 'None'}
                            </div>
                          </td>
                        </tr>
                      )}
                    </>
                  )
                })
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}
