import { useState, useEffect } from 'react'
import { apiFetch } from '../../api/client'

interface AssemblyComponent {
  component_id: string
  name: string
  role: string
  line: number | null
  size_mm: [number, number, number]
  center_mm: [number, number, number]
  approval_state: string
  triangles: number
  vertices: number
}

interface CadAssemblyManagerProps {
  userRole?: string | null
}

export default function CadAssemblyManager({ userRole = 'viewer' }: CadAssemblyManagerProps) {
  const [modelType, setModelType] = useState<'production' | 'twin'>('production')
  const [components, setComponents] = useState<AssemblyComponent[]>([])
  const [isLoading, setIsLoading] = useState(false)
  const [selectedRole, setSelectedRole] = useState<string>('all')
  const [searchQuery, setSearchQuery] = useState('')
  const [uploadStatus, setUploadStatus] = useState<string | null>(null)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const [isUploading, setIsUploading] = useState(false)

  const isAdmin = userRole === 'admin'

  useEffect(() => {
    setIsLoading(true)
    apiFetch<{ total: number; components: AssemblyComponent[] }>('/cad/components?limit=200')
      .then((res) => {
        if (res && res.components) {
          setComponents(res.components)
        }
      })
      .catch((err: any) => {
        setUploadError(err?.message || 'Failed to load CAD components')
      })
      .finally(() => setIsLoading(false))
  }, [modelType])

  const handleRealFileUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const files = event.target.files
    if (!files || files.length === 0) return
    setUploadError(null)
    setUploadStatus(null)
    setIsUploading(true)

    try {
      const formData = new FormData()
      Array.from(files).forEach((f) => formData.append('files', f))
      formData.append('target_model', modelType)

      const data = await apiFetch<any>('/cad/upload', {
        method: 'POST',
        body: formData,
      })

      setUploadStatus(
        `Uploaded & validated ${data.files_count} file(s) (${data.total_triangles} triangles). Manifest persisted in canonical SolidWorks coordinates.`
      )
      const compRes = await apiFetch<{ total: number; components: AssemblyComponent[] }>('/cad/components?limit=200')
      if (compRes && compRes.components) {
        setComponents(compRes.components)
      }
    } catch (err: any) {
      setUploadError(err.message || 'File upload error')
    } finally {
      setIsUploading(false)
      event.target.value = ''
    }
  }

  const filteredComponents = components.filter((c) => {
    const matchesRole = selectedRole === 'all' || c.role === selectedRole
    const matchesSearch =
      c.name.toLowerCase().includes(searchQuery.toLowerCase()) ||
      c.component_id.toLowerCase().includes(searchQuery.toLowerCase())
    return matchesRole && matchesSearch
  })

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap justify-between items-center gap-4">
        <div>
          <span className="text-[11px] font-mono uppercase tracking-[0.2em] text-orange-400">SolidWorks Geometry</span>
          <h1 className="text-2xl font-bold text-white mt-0.5">CAD Assembly Manager</h1>
          <p className="text-xs text-zinc-400 mt-1">
            Multi-STL, STEP AP214, GLB &amp; ZIP assembly importer in canonical SolidWorks millimeter coordinates.
          </p>
        </div>

        <div className="flex bg-[#0b0b0f] border border-white/10 rounded-xl p-1 gap-1">
          <button
            onClick={() => setModelType('production')}
            className={`px-4 py-1.5 rounded-lg text-xs font-semibold transition ${
              modelType === 'production' ? 'bg-orange-500 text-black' : 'text-zinc-400 hover:text-white'
            }`}
          >
            Production Model
          </button>
          <button
            onClick={() => setModelType('twin')}
            className={`px-4 py-1.5 rounded-lg text-xs font-semibold transition ${
              modelType === 'twin' ? 'bg-orange-500 text-black' : 'text-zinc-400 hover:text-white'
            }`}
          >
            Digital Twin Model
          </button>
        </div>
      </div>

      {uploadStatus && (
        <div className="bg-emerald-950/40 border border-emerald-500/40 rounded-xl p-4 text-xs text-emerald-200 font-mono flex items-center justify-between">
          <span>✓ {uploadStatus}</span>
          <button onClick={() => setUploadStatus(null)} className="text-zinc-400 hover:text-white">✕</button>
        </div>
      )}

      {uploadError && (
        <div className="bg-red-950/40 border border-red-500/40 rounded-xl p-4 text-xs text-red-200 font-mono flex items-center justify-between">
          <span>✗ {uploadError}</span>
          <button onClick={() => setUploadError(null)} className="text-zinc-400 hover:text-white">✕</button>
        </div>
      )}

      <div className="bg-[#0b0b0f] border border-dashed border-white/15 hover:border-orange-500/50 rounded-2xl p-8 text-center transition">
        <h3 className="font-semibold text-sm text-white">Upload Multi-STL, STEP, GLB or ZIP Assembly</h3>
        <p className="text-xs text-zinc-400 mt-1 max-w-md mx-auto">
          {isAdmin
            ? 'Files are parsed, validated, and persisted into the active CAD assembly manifest.'
            : 'CAD uploads require Administrator privileges. Read-only validation & inspection remains enabled.'}
        </p>
        <div className="mt-4 flex flex-wrap justify-center gap-3">
          {isAdmin && (
            <label
              className={`bg-orange-500 hover:bg-orange-400 text-black font-semibold text-xs px-5 py-2.5 rounded-xl cursor-pointer transition ${
                isUploading ? 'opacity-50 pointer-events-none' : ''
              }`}
            >
              {isUploading ? 'Validating & Uploading…' : 'Browse STL / STEP / ZIP / GLB'}
              <input
                type="file"
                multiple
                accept=".stl,.zip,.step,.stp,.glb"
                onChange={handleRealFileUpload}
                className="hidden"
                disabled={isUploading}
              />
            </label>
          )}
          <button
            onClick={async () => {
              setUploadError(null)
              try {
                const res = await apiFetch<any>('/cad/validate')
                setUploadStatus(
                  `CAD Integrity: ${res.status} (${res.mesh_count} meshes, ${res.primary_hoppers_count} hoppers, ${res.step_source_bytes} bytes STEP source)`
                )
              } catch (e: any) {
                setUploadError(`Validation failed: ${e.message}`)
              }
            }}
            className="bg-white/[0.05] hover:bg-white/[0.1] border border-white/15 text-zinc-100 text-xs px-5 py-2.5 rounded-xl transition"
          >
            Verify CAD &amp; Assembly Integrity
          </button>
        </div>
      </div>

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 text-xs font-mono">
        <div className="bg-[#0b0b0f] border border-white/10 p-4 rounded-xl">
          <span className="text-zinc-500 block uppercase text-[10px]">Active STEP Source</span>
          <span className="text-white font-bold mt-1 block">factory-assembly.step</span>
          <span className="text-emerald-400 text-[11px]">168 STEP Meshes Active</span>
        </div>
        <div className="bg-[#0b0b0f] border border-white/10 p-4 rounded-xl">
          <span className="text-zinc-500 block uppercase text-[10px]">Coordinate Frame</span>
          <span className="text-white font-bold mt-1 block">SolidWorks Y-Up</span>
          <span className="text-zinc-400 text-[11px]">X: Belt, Z: Cross-Line</span>
        </div>
        <div className="bg-[#0b0b0f] border border-white/10 p-4 rounded-xl">
          <span className="text-zinc-500 block uppercase text-[10px]">Units &amp; Scale</span>
          <span className="text-white font-bold mt-1 block">Millimeters (mm)</span>
          <span className="text-emerald-400 text-[11px]">1:1 SolidWorks Scale</span>
        </div>
        <div className="bg-[#0b0b0f] border border-white/10 p-4 rounded-xl">
          <span className="text-zinc-500 block uppercase text-[10px]">Mapped Occurrences</span>
          <span className="text-white font-bold mt-1 block">{components.length} Items</span>
          <span className="text-orange-400 text-[11px]">12 Hoppers · 7 Conveyors</span>
        </div>
      </div>

      <div className="flex flex-wrap gap-3 items-center">
        <input
          type="text"
          placeholder="Search by component name or ID..."
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          className="flex-1 min-w-[200px] bg-[#0b0b0f] border border-white/15 rounded-xl px-4 py-2 text-xs text-white placeholder-zinc-600 focus:outline-none focus:border-orange-500"
        />
        <select
          value={selectedRole}
          onChange={(e) => setSelectedRole(e.target.value)}
          className="bg-[#0b0b0f] border border-white/15 rounded-xl px-3 py-2 text-xs text-zinc-300 focus:outline-none"
        >
          <option value="all">All Roles</option>
          <option value="hopper">Primary Hopper</option>
          <option value="dispenser">Dispenser</option>
          <option value="conveyor">Conveyor</option>
          <option value="chute">Chute</option>
          <option value="roller">Roller</option>
        </select>
      </div>

      <div className="bg-[#0b0b0f] border border-white/10 rounded-2xl overflow-x-auto">
        <table className="w-full text-left text-xs font-mono">
          <thead className="bg-[#050507] border-b border-white/10 text-zinc-400 uppercase text-[10px]">
            <tr>
              <th className="p-3">ID</th>
              <th className="p-3">Component Name</th>
              <th className="p-3">Role</th>
              <th className="p-3">Line</th>
              <th className="p-3">Center (mm)</th>
              <th className="p-3">Size (mm)</th>
              <th className="p-3">Approval</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-white/5">
            {isLoading ? (
              <tr>
                <td colSpan={7} className="p-6 text-center text-zinc-500">Loading assembly components…</td>
              </tr>
            ) : filteredComponents.length === 0 ? (
              <tr>
                <td colSpan={7} className="p-6 text-center text-zinc-500">No components match filter.</td>
              </tr>
            ) : (
              filteredComponents.slice(0, 50).map((c) => (
                <tr key={c.component_id} className="hover:bg-white/[0.03] transition">
                  <td className="p-3 font-semibold text-orange-400">{c.component_id}</td>
                  <td className="p-3 text-zinc-200">{c.name}</td>
                  <td className="p-3">
                    <span className="px-2 py-0.5 rounded bg-white/[0.05] border border-white/10 text-zinc-300 text-[10px] uppercase">
                      {c.role}
                    </span>
                  </td>
                  <td className="p-3 text-zinc-300">{c.line ? `Line ${c.line}` : 'Shared'}</td>
                  <td className="p-3 text-zinc-400">[{c.center_mm.map((v) => v.toFixed(1)).join(', ')}]</td>
                  <td className="p-3 text-zinc-400">{c.size_mm.map((v) => v.toFixed(0)).join(' × ')}</td>
                  <td className="p-3">
                    <span
                      className={`px-2 py-0.5 rounded text-[10px] font-bold ${
                        c.approval_state === 'APPROVED'
                          ? 'bg-emerald-500/15 text-emerald-300 border border-emerald-500/30'
                          : 'bg-orange-500/15 text-orange-300 border border-orange-500/30'
                      }`}
                    >
                      {c.approval_state}
                    </span>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
