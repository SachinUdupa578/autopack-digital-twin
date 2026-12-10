import { useEffect } from 'react'
import { WsConnectionStatus } from '../../api/client'
import MachineHealth from '../health/MachineHealth'

interface TelemetryDrawerProps {
  isOpen: boolean
  onClose: () => void
  twinData: any
  telemetrySnap: any
  wsStatus: WsConnectionStatus
  userRole: string | null
  onRefreshState: () => void
}

export default function TelemetryDrawer({
  isOpen,
  onClose,
  twinData,
  telemetrySnap,
  wsStatus,
  userRole,
  onRefreshState,
}: TelemetryDrawerProps) {
  useEffect(() => {
    if (!isOpen) return
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => window.removeEventListener('keydown', handleKeyDown)
  }, [isOpen, onClose])

  return (
    <div
      className={`fixed inset-0 z-50 ${isOpen ? 'pointer-events-auto' : 'pointer-events-none'}`}
      aria-hidden={!isOpen}
    >
      {/* Backdrop */}
      <div
        onClick={onClose}
        className={`fixed inset-0 bg-black/75 backdrop-blur-sm transition-opacity duration-300 ${
          isOpen ? 'opacity-100' : 'opacity-0'
        }`}
      />

      {/* Right-to-Left Slide-Out Drawer */}
      <aside
        role="dialog"
        aria-label="Telemetry & Machine Health Graphs"
        className={`fixed top-0 right-0 bottom-0 w-full max-w-5xl bg-[#09090B] border-l border-[#27272A] shadow-2xl flex flex-col transform transition-transform duration-300 ease-out ${
          isOpen ? 'translate-x-0' : 'translate-x-full'
        }`}
      >
        {/* Drawer Header */}
        <div className="px-5 py-4 border-b border-[#27272A] bg-[#111113] flex items-center justify-between gap-4 shrink-0">
          <div className="flex items-center gap-2.5">
            <span className="w-2 h-2 rounded-full bg-[#FAFAFA]" />
            <div>
              <h2 className="text-sm font-bold text-[#FAFAFA]">Telemetry &amp; Machine Health</h2>
              <p className="text-[11px] font-mono text-zinc-400">
                Side-by-side live asset telemetry graphs · Press Esc or click outside to close
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={onClose}
            aria-label="Close telemetry drawer"
            className="px-3 py-1.5 rounded-lg bg-[#09090B] border border-[#27272A] hover:border-[#3F3F46] hover:bg-[#1C1C20] text-xs font-mono text-zinc-300 hover:text-[#FAFAFA] transition flex items-center gap-1.5"
          >
            <span>Close</span>
            <span>✕</span>
          </button>
        </div>

        {/* Drawer Body */}
        <div className="flex-1 overflow-y-auto p-5">
          {isOpen && (
            <MachineHealth
              twinData={twinData}
              telemetrySnap={telemetrySnap}
              wsStatus={wsStatus}
              userRole={userRole}
              onRefreshState={onRefreshState}
            />
          )}
        </div>
      </aside>
    </div>
  )
}
