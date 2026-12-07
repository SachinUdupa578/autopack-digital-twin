import { useState, useEffect } from 'react'
import { apiFetch } from '../../api/client'

interface CadComponent {
  component_id: string
  name: string
  role: string
  size_mm: [number, number, number]
  center_mm: [number, number, number]
  approval_state: string
  color?: string
  line?: number
}

const APPROVAL_COLORS: Record<string, string> = {
  APPROVED: 'text-emerald-400',
  PENDING: 'text-orange-400',
  REJECTED: 'text-red-400',
}

export default function CadEditor({ userRole = 'viewer' }: { userRole?: string | null }) {
  const [components, setComponents] = useState<CadComponent[]>([])
  const [selected, setSelected] = useState<CadComponent | null>(null)
  const [filterRole, setFilterRole] = useState<string>('all')
  const [editName, setEditName] = useState<string>('')
  const [editRole, setEditRole] = useState<string>('')
  const [editLine, setEditLine] = useState<string>('')
  const [saveStatus, setSaveStatus] = useState<string>('')
  const [error, setError] = useState<string>('')
  const [page, setPage] = useState(0)
  const PAGE_SIZE = 15
  const isAdmin = userRole === 'admin'

  useEffect(() => {
    apiFetch('/cad/components')
      .then((d) => setComponents(Array.isArray(d) ? d : d.components ?? []))
      .catch((err: any) => setError(err.message || 'Error loading CAD components'))
  }, [])

  const roles = ['all', ...Array.from(new Set(components.map((c) => c.role))).sort()]
  const filtered = filterRole === 'all' ? components : components.filter((c) => c.role === filterRole)
  const paged = filtered.slice(page * PAGE_SIZE, (page + 1) * PAGE_SIZE)
  const totalPages = Math.ceil(filtered.length / PAGE_SIZE)

  const selectComponent = (comp: CadComponent) => {
    setSelected(comp)
    setEditName(comp.name)
    setEditRole(comp.role)
    setEditLine(comp.line ? String(comp.line) : '')
    setSaveStatus('')
  }

  const saveComponentEdits = async () => {
    if (!selected || !isAdmin) return
    setSaveStatus('Saving…')
    try {
      const data = await apiFetch(`/cad/components/${selected.component_id}`, {
        method: 'PATCH',
        body: JSON.stringify({
          name: editName,
          role: editRole,
          line: editLine ? parseInt(editLine) : null,
        }),
      })
      if (data.status === 'ok') {
        setSaveStatus('✓ Properties Saved')
        setComponents((cs) =>
          cs.map((c) =>
            c.component_id === selected.component_id
              ? { ...c, name: editName, role: editRole, line: editLine ? parseInt(editLine) : undefined }
              : c
          )
        )
        setSelected((s) => (s ? { ...s, name: editName, role: editRole, line: editLine ? parseInt(editLine) : undefined } : null))
      } else {
        setSaveStatus('✗ Error')
      }
    } catch (err: any) {
      setSaveStatus(`✗ ${err.message || 'Save failed'}`)
    }
  }

  const saveApproval = async (state: string) => {
    if (!selected || !isAdmin) return
    setSaveStatus('Saving…')
    try {
      const data = await apiFetch(`/cad/components/${selected.component_id}`, {
        method: 'PATCH',
        body: JSON.stringify({ approval_state: state }),
      })
      if (data.status === 'ok') {
        setSaveStatus('✓ State Saved')
        setComponents((cs) => cs.map((c) => (c.component_id === selected.component_id ? { ...c, approval_state: state } : c)))
        setSelected((s) => (s ? { ...s, approval_state: state } : null))
      } else {
        setSaveStatus('✗ Error')
      }
    } catch (err: any) {
      setSaveStatus(`✗ ${err.message || 'Save failed'}`)
    }
  }

  return (
    <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-6 space-y-4">
      <div>
        <h3 className="font-bold text-base text-white">CAD Component Hierarchy &amp; Mapping</h3>
        <p className="text-xs text-zinc-400">
          168 STEP AP214 components from factory assembly. {isAdmin ? 'Admin may edit roles and approvals.' : 'Read-only inspection.'}
        </p>
      </div>

      {error && <div className="text-xs text-orange-300 bg-orange-950/30 border border-orange-500/40 px-3 py-2 rounded-xl">{error}</div>}

      <div className="flex flex-col lg:flex-row gap-5">
        <div className="flex-1 space-y-3">
          <div className="flex items-center gap-2 flex-wrap">
            {roles.slice(0, 8).map((r) => (
              <button
                key={r}
                onClick={() => { setFilterRole(r); setPage(0) }}
                className={`text-xs px-2.5 py-1 rounded-full border transition ${
                  filterRole === r
                    ? 'bg-orange-500 border-orange-500 text-black font-semibold'
                    : 'border-white/10 text-zinc-400 hover:text-white'
                }`}
              >
                {r}
              </button>
            ))}
            <span className="text-xs font-mono text-zinc-500 ml-auto">{filtered.length} components</span>
          </div>

          <div className="bg-[#050507] rounded-xl border border-white/10 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-white/[0.03] text-zinc-400 uppercase font-mono text-[10px]">
                <tr>
                  <th className="p-2.5">Name</th>
                  <th className="p-2.5">Role</th>
                  <th className="p-2.5">Line</th>
                  <th className="p-2.5">Approval</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/5">
                {paged.map((comp) => (
                  <tr
                    key={comp.component_id}
                    onClick={() => selectComponent(comp)}
                    className={`cursor-pointer transition ${
                      selected?.component_id === comp.component_id ? 'bg-orange-500/10' : 'hover:bg-white/[0.03]'
                    }`}
                  >
                    <td className="p-2.5 font-mono text-zinc-200 truncate max-w-[180px]">{comp.name}</td>
                    <td className="p-2.5 text-orange-400">{comp.role}</td>
                    <td className="p-2.5 text-zinc-400">{comp.line ?? '—'}</td>
                    <td className={`p-2.5 font-bold ${APPROVAL_COLORS[comp.approval_state] ?? 'text-zinc-400'}`}>
                      {comp.approval_state}
                    </td>
                  </tr>
                ))}
                {paged.length === 0 && (
                  <tr>
                    <td colSpan={4} className="p-4 text-center text-zinc-500">No components loaded.</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>

          {totalPages > 1 && (
            <div className="flex items-center gap-2 text-xs">
              <button
                onClick={() => setPage((p) => Math.max(0, p - 1))}
                disabled={page === 0}
                className="px-3 py-1 bg-[#050507] border border-white/10 rounded-lg disabled:opacity-40"
              >
                ← Prev
              </button>
              <span className="text-zinc-400 font-mono">Page {page + 1} / {totalPages}</span>
              <button
                onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}
                disabled={page === totalPages - 1}
                className="px-3 py-1 bg-[#050507] border border-white/10 rounded-lg disabled:opacity-40"
              >
                Next →
              </button>
            </div>
          )}
        </div>

        <div className="lg:w-64 space-y-3">
          <div className="text-xs font-mono font-bold text-zinc-400 uppercase">Component Inspector</div>
          {selected ? (
            <>
              <div className="bg-[#050507] border border-white/10 rounded-xl p-3 text-xs font-mono space-y-1.5">
                <div className="text-zinc-500">ID: <span className="text-white break-all">{selected.component_id}</span></div>
                <div className="text-zinc-500">Name: <span className="text-orange-300 break-all">{selected.name}</span></div>
                <div className="text-zinc-500">Role: <span className="text-zinc-200">{selected.role}</span></div>
                <div className="text-zinc-500">Size: <span className="text-zinc-300">{selected.size_mm?.map((v) => v.toFixed(1)).join(' × ')}</span></div>
                <div className="text-zinc-500">Center: <span className="text-zinc-300">{selected.center_mm?.map((v) => v.toFixed(1)).join(', ')}</span></div>
                <div className={`font-bold ${APPROVAL_COLORS[selected.approval_state] ?? 'text-zinc-400'}`}>
                  State: {selected.approval_state}
                </div>
              </div>

              {isAdmin && (
                <>
                  <div className="space-y-2 p-3 bg-[#050507] rounded-xl border border-white/10 text-xs">
                    <div className="font-bold text-zinc-300">Edit Metadata</div>
                    <input
                      type="text"
                      value={editName}
                      onChange={(e) => setEditName(e.target.value)}
                      className="w-full bg-[#0b0b0f] border border-white/15 rounded-lg px-2.5 py-1.5 text-white font-mono"
                    />
                    <input
                      type="text"
                      value={editRole}
                      onChange={(e) => setEditRole(e.target.value)}
                      className="w-full bg-[#0b0b0f] border border-white/15 rounded-lg px-2.5 py-1.5 text-white font-mono"
                    />
                    <input
                      type="number"
                      placeholder="Line (1-3)"
                      value={editLine}
                      onChange={(e) => setEditLine(e.target.value)}
                      className="w-full bg-[#0b0b0f] border border-white/15 rounded-lg px-2.5 py-1.5 text-white font-mono"
                    />
                    <button
                      onClick={saveComponentEdits}
                      className="w-full py-2 bg-orange-500 hover:bg-orange-400 text-black font-semibold rounded-lg transition"
                    >
                      Save Properties
                    </button>
                  </div>

                  <div className="grid grid-cols-3 gap-1.5">
                    {['APPROVED', 'PENDING', 'REJECTED'].map((s) => (
                      <button
                        key={s}
                        onClick={() => saveApproval(s)}
                        className={`py-1.5 text-[10px] font-mono font-bold rounded-lg border transition ${
                          selected.approval_state === s
                            ? 'bg-orange-500/20 border-orange-500 text-orange-300'
                            : 'border-white/10 text-zinc-400 hover:bg-white/5'
                        }`}
                      >
                        {s}
                      </button>
                    ))}
                  </div>
                </>
              )}
              {saveStatus && (
                <div className={`text-xs font-mono ${saveStatus.startsWith('✓') ? 'text-emerald-400' : 'text-red-400'}`}>
                  {saveStatus}
                </div>
              )}
            </>
          ) : (
            <div className="text-xs text-zinc-500 italic">Click a component to inspect it.</div>
          )}
        </div>
      </div>
    </div>
  )
}
