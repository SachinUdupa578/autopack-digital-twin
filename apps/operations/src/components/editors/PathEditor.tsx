import { useState, useEffect } from 'react'
import { apiFetch } from '../../api/client'

interface GraphNode {
  node_id: string
  node_type: string
  line?: number
  position?: number
  x?: number
  y?: number
}

interface GraphEdge {
  edge_id: string
  from_node: string
  to_node: string
  speed_mm_s: number
  capacity_boxes: number
  length_mm: number
  edge_type: string
}

interface PathGraph {
  version?: string
  is_valid?: boolean
  validation_issues?: string[]
  nodes: GraphNode[]
  edges: GraphEdge[]
}

function layoutNodes(nodes: GraphNode[]): GraphNode[] {
  const NODE_LAYOUT: Record<string, { x: number; y: number }> = {
    'node-storage': { x: 260, y: 35 },
    'jct-branch-L1': { x: 260, y: 100 },
    'fill-L1': { x: 110, y: 100 },
    'jct-branch-L2': { x: 260, y: 180 },
    'fill-L2': { x: 110, y: 180 },
    'jct-branch-L3': { x: 260, y: 260 },
    'fill-L3': { x: 110, y: 260 },
    'terminal-sink': { x: 260, y: 325 },
  }
  return nodes.map((n) => ({ ...n, ...(NODE_LAYOUT[n.node_id] ?? { x: 200, y: 160 }) }))
}

export default function PathEditor({ userRole = 'viewer' }: { userRole?: string | null }) {
  const [graph, setGraph] = useState<PathGraph | null>(null)
  const [selectedEdge, setSelectedEdge] = useState<GraphEdge | null>(null)
  const [editSpeed, setEditSpeed] = useState<string>('')
  const [editCapacity, setEditCapacity] = useState<string>('')
  const [editLength, setEditLength] = useState<string>('')
  const [saveStatus, setSaveStatus] = useState<string>('')
  const [error, setError] = useState<string>('')
  const isAdmin = userRole === 'admin'

  useEffect(() => {
    apiFetch('/path-graph')
      .then((d) =>
        setGraph({
          version: d.version,
          is_valid: d.is_valid,
          validation_issues: d.validation_issues ?? [],
          nodes: layoutNodes(d.nodes ?? []),
          edges: d.edges ?? [],
        })
      )
      .catch((err: any) => setError(err.message || 'Error loading path graph'))
  }, [])

  const selectEdge = (edge: GraphEdge) => {
    setSelectedEdge(edge)
    setEditSpeed(String(edge.speed_mm_s))
    setEditCapacity(String(edge.capacity_boxes ?? 1))
    setEditLength(String(edge.length_mm))
    setSaveStatus('')
  }

  const saveEdge = async () => {
    if (!selectedEdge || !isAdmin) return
    setSaveStatus('Saving…')
    try {
      const data = await apiFetch(`/path-graph/edges/${selectedEdge.edge_id}`, {
        method: 'PUT',
        body: JSON.stringify({
          speed_mm_s: parseFloat(editSpeed),
          capacity_boxes: parseInt(editCapacity) || 1,
          length_mm: parseFloat(editLength) || selectedEdge.length_mm,
        }),
      })
      setSaveStatus(data.status === 'ok' ? '✓ Saved & Validated' : '✗ Error')
      const d2 = await apiFetch('/path-graph')
      setGraph({
        version: d2.version,
        is_valid: d2.is_valid,
        validation_issues: d2.validation_issues ?? [],
        nodes: layoutNodes(d2.nodes ?? []),
        edges: d2.edges ?? [],
      })
    } catch (err: any) {
      setSaveStatus(`✗ ${err.message || 'Save failed'}`)
    }
  }

  const getNodePos = (nodeId: string) => {
    const n = graph?.nodes.find((nd) => nd.node_id === nodeId)
    return n ? { x: n.x ?? 0, y: n.y ?? 0 } : { x: 0, y: 0 }
  }

  const nodeColor = (nt: string) => {
    if (nt === 'storage' || nt === 'source') return '#10b981'
    if (nt === 'sink') return '#ef4444'
    if (nt === 'junction') return '#f97316'
    return '#fb923c'
  }

  return (
    <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl p-6 space-y-4">
      <div className="flex flex-wrap justify-between items-start gap-3">
        <div>
          <h3 className="font-bold text-base text-white">Production Conveyor &amp; Branch Path Graph</h3>
          <p className="text-xs text-zinc-400">
            Click an edge to inspect speed, box capacity, and length. Admin privileges required to persist edits.
          </p>
        </div>
        {graph && (
          <div
            className={`text-xs font-mono px-3 py-1 rounded-full border ${
              graph.is_valid
                ? 'bg-emerald-500/10 border-emerald-500/30 text-emerald-300'
                : 'bg-red-500/10 border-red-500/30 text-red-300'
            }`}
          >
            v{graph.version || '1.0.0'} · {graph.is_valid ? 'REACHABILITY PASS' : `INVALID (${graph.validation_issues?.length || 0})`}
          </div>
        )}
      </div>

      {error && <div className="text-xs text-orange-300 bg-orange-950/30 border border-orange-500/40 px-3 py-2 rounded-xl">{error}</div>}
      {graph && graph.validation_issues && graph.validation_issues.length > 0 && (
        <div className="text-xs text-red-300 bg-red-950/40 border border-red-500/40 px-3 py-2 rounded-xl font-mono">
          {graph.validation_issues.join('; ')}
        </div>
      )}

      {graph ? (
        <div className="flex flex-col lg:flex-row gap-5">
          <svg viewBox="0 0 380 360" className="flex-1 bg-[#050507] rounded-2xl border border-white/10 h-80 cursor-pointer">
            {graph.edges.map((edge) => {
              const from = getNodePos(edge.from_node)
              const to = getNodePos(edge.to_node)
              const isSelected = selectedEdge?.edge_id === edge.edge_id
              const mx = (from.x + to.x) / 2
              const my = (from.y + to.y) / 2
              return (
                <g key={edge.edge_id} onClick={() => selectEdge(edge)} className="cursor-pointer">
                  <line
                    x1={from.x}
                    y1={from.y}
                    x2={to.x}
                    y2={to.y}
                    stroke={isSelected ? '#f97316' : '#3f3f46'}
                    strokeWidth={isSelected ? 3 : 2}
                  />
                  <rect x={mx - 20} y={my - 8} width={40} height={14} rx={4} fill="#0b0b0f" stroke="#27272a" strokeWidth={0.6} />
                  <text x={mx} y={my + 2.5} fontSize={7} textAnchor="middle" fill={isSelected ? '#fb923c' : '#a1a1aa'}>
                    {edge.speed_mm_s}mm/s
                  </text>
                </g>
              )
            })}

            {graph.nodes.map((node) => (
              <g key={node.node_id}>
                <circle cx={node.x} cy={node.y} r={9.5} fill={nodeColor(node.node_type ?? '')} stroke="#050507" strokeWidth={2.5} />
                <text x={node.x} y={(node.y ?? 0) + 20} fontSize={6} textAnchor="middle" fill="#a1a1aa">
                  {node.node_id}
                </text>
              </g>
            ))}
          </svg>

          <div className="lg:w-64 space-y-3">
            <div className="text-xs font-mono font-bold text-zinc-400 uppercase">Edge Properties</div>
            {selectedEdge ? (
              <>
                <div className="bg-[#050507] border border-white/10 rounded-xl p-3 text-xs font-mono space-y-1">
                  <div className="text-zinc-500">ID: <span className="text-white">{selectedEdge.edge_id}</span></div>
                  <div className="text-zinc-500">From: <span className="text-orange-400">{selectedEdge.from_node}</span></div>
                  <div className="text-zinc-500">To: <span className="text-orange-400">{selectedEdge.to_node}</span></div>
                  <div className="text-zinc-500">Type: <span className="text-zinc-200">{selectedEdge.edge_type}</span></div>
                </div>
                <div>
                  <label className="text-xs text-zinc-400 block mb-1">Speed (mm/s)</label>
                  <input
                    type="number"
                    disabled={!isAdmin}
                    value={editSpeed}
                    onChange={(e) => setEditSpeed(e.target.value)}
                    className="w-full bg-[#050507] border border-white/15 rounded-xl p-2 font-mono text-sm text-white disabled:opacity-50"
                  />
                </div>
                <div>
                  <label className="text-xs text-zinc-400 block mb-1">Capacity (boxes)</label>
                  <input
                    type="number"
                    disabled={!isAdmin}
                    value={editCapacity}
                    onChange={(e) => setEditCapacity(e.target.value)}
                    className="w-full bg-[#050507] border border-white/15 rounded-xl p-2 font-mono text-sm text-white disabled:opacity-50"
                  />
                </div>
                <div>
                  <label className="text-xs text-zinc-400 block mb-1">Length (mm)</label>
                  <input
                    type="number"
                    disabled={!isAdmin}
                    value={editLength}
                    onChange={(e) => setEditLength(e.target.value)}
                    className="w-full bg-[#050507] border border-white/15 rounded-xl p-2 font-mono text-sm text-white disabled:opacity-50"
                  />
                </div>
                {isAdmin && (
                  <button
                    onClick={saveEdge}
                    className="w-full py-2.5 bg-orange-500 hover:bg-orange-400 text-black text-xs font-semibold rounded-xl transition"
                  >
                    Save Edge Parameters
                  </button>
                )}
                {saveStatus && (
                  <div className={`text-xs font-mono ${saveStatus.startsWith('✓') ? 'text-emerald-400' : 'text-red-400'}`}>
                    {saveStatus}
                  </div>
                )}
              </>
            ) : (
              <div className="text-xs text-zinc-500 italic">Click an edge on the graph to inspect it.</div>
            )}
          </div>
        </div>
      ) : (
        <div className="text-xs text-zinc-500 text-center py-8">Loading path graph…</div>
      )}
    </div>
  )
}
