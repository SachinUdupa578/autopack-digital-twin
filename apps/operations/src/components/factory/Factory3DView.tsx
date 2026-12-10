import { useEffect, useRef, useState } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { apiFetch, getCadAssetUrl } from '../../api/client'
import {
  DEFAULT_HOPPER_BALL_SCALE,
  HOPPER_BALL_BASE_RADIUS,
  HopperBounds,
  INITIAL_HOPPER_CAPACITY,
  computeHopperBallLayout,
  getDefaultHopperBounds,
  matchHopperSlotFromBounds,
} from '../shared/hopperBallLayout'

interface CameraPreset {
  label: string
  position: [number, number, number]
  target: [number, number, number]
}

const PRESETS: Record<string, CameraPreset> = {
  factory_overview: { label: 'Overview', position: [50, 220, 240], target: [45, 5, -47] },
  line1_close: { label: 'Line 1', position: [20, 90, 110], target: [20, 0, 10] },
  line2_close: { label: 'Line 2', position: [20, 90, 50], target: [20, 0, -47] },
  line3_close: { label: 'Line 3', position: [20, 90, -10], target: [20, 0, -104] },
  filling_station: { label: 'Main & Branches', position: [155, 55, 50], target: [95, -25, -47] },
}

const DEFAULT_STORAGE_COORD: [number, number, number] = [121, -29, 28]

const SKU_COLORS: Record<string, string> = {
  P1: '#ef4444',
  P2: '#eab308',
  P3: '#3b82f6',
  P4: '#22c55e',
}

interface SimBoxState {
  id: string
  state: string
  order_id?: string | null
  current_node: string
  x_mm: number
  y_mm: number
  z_mm: number
  fill_count: number
  capacity: number
  contents?: Record<string, number>
}

interface SimBallState {
  ball_id: string
  sku: string
  hex_color: string
  x_mm: number
  y_mm: number
  z_mm: number
  box_id: string
}

interface Factory3DViewProps {
  systemRunning?: boolean
  heightClass?: string
}

export default function Factory3DView({ systemRunning = false, heightClass = 'h-[560px]' }: Factory3DViewProps) {
  const mountRef = useRef<HTMLDivElement>(null)
  const [cameraPreset, setCameraPreset] = useState<string>('factory_overview')
  const [meshCount, setMeshCount] = useState<number>(0)
  const [cadError, setCadError] = useState<string | null>(null)
  const [selectedComponent, setSelectedComponent] = useState<string | null>(null)
  const [simStats, setSimStats] = useState<{ activeBalls: number; activeBoxes: number; conserved: boolean }>({
    activeBalls: 0,
    activeBoxes: 0,
    conserved: true,
  })

  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null)
  const controlsRef = useRef<OrbitControls | null>(null)
  const boxesRef = useRef<Map<string, THREE.Mesh>>(new Map())
  const ballsGroupRef = useRef<THREE.Group | null>(null)
  const ballMaterialsRef = useRef<Record<string, THREE.MeshPhysicalMaterial>>({})
  const ballGeomRef = useRef<THREE.SphereGeometry | null>(null)
  const hopperBallMeshesRef = useRef<Record<string, THREE.InstancedMesh>>({})
  const hopperBoundsRef = useRef<Record<string, HopperBounds>>({})
  const lastHopperSigRef = useRef<string>('')
  const simStateRef = useRef<{ boxes: SimBoxState[]; active_balls: SimBallState[]; hoppers?: any[] }>({
    boxes: [],
    active_balls: [],
    hoppers: [],
  })

  useEffect(() => {
    const container = mountRef.current
    if (!container) return

    const width = container.clientWidth || 800
    const height = container.clientHeight || 560

    const scene = new THREE.Scene()
    scene.background = new THREE.Color('#050507')

    const camera = new THREE.PerspectiveCamera(45, width / height, 1, 2000)
    camera.up.set(0, 1, 0)
    camera.position.set(...PRESETS.factory_overview.position)
    cameraRef.current = camera

    const renderer = new THREE.WebGLRenderer({ antialias: true })
    renderer.setSize(width, height)
    renderer.setPixelRatio(window.devicePixelRatio)
    container.appendChild(renderer.domElement)

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.dampingFactor = 0.08
    controls.target.set(...PRESETS.factory_overview.target)
    controls.update()
    controlsRef.current = controls

    scene.add(new THREE.AmbientLight(0xffffff, 0.72))
    const dirLight1 = new THREE.DirectionalLight(0xffffff, 1.25)
    dirLight1.position.set(100, 300, 200)
    scene.add(dirLight1)
    const dirLight2 = new THREE.DirectionalLight(0xfb923c, 0.42)
    dirLight2.position.set(-100, 110, -180)
    scene.add(dirLight2)

    const grid = new THREE.GridHelper(340, 34, '#27272e', '#101015')
    grid.position.y = -46
    scene.add(grid)

    let cancelled = false
    setCadError(null)
    fetch(getCadAssetUrl('/cad-files/scenes/factory-real-geometry.json'))
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status} fetching factory-real-geometry.json`)
        return res.json()
      })
      .then((data) => {
        if (cancelled) return
        if (!data.meshes || !Array.isArray(data.meshes) || data.meshes.length === 0) {
          throw new Error('Invalid CAD geometry payload: no STEP meshes present')
        }
        setMeshCount(data.meshes.length)

        data.meshes.forEach((m: any) => {
          if (!m.positions || m.positions.length === 0) return
          const geom = new THREE.BufferGeometry()
          geom.setAttribute('position', new THREE.Float32BufferAttribute(m.positions, 3))
          if (m.normals && m.normals.length > 0) {
            geom.setAttribute('normal', new THREE.Float32BufferAttribute(m.normals, 3))
          } else {
            geom.computeVertexNormals()
          }
          if (m.indices && m.indices.length > 0) {
            geom.setIndex(m.indices)
          }

          let meshColor = m.color || '#52525b'
          const isHopper = m.name.includes('Storage')
          if (isHopper) meshColor = '#71717a'
          else if (m.name.includes('Dispenser')) meshColor = '#f59e0b'
          else if (m.name.includes('Belt') || m.name.includes('Conveyer')) meshColor = '#18181b'
          else if (m.name.includes('Roller')) meshColor = '#a1a1aa'

          const mat = new THREE.MeshStandardMaterial({
            color: meshColor,
            metalness: 0.28,
            roughness: 0.52,
            transparent: isHopper,
            opacity: isHopper ? 0.52 : 1.0,
            side: THREE.DoubleSide,
          })

          const mesh = new THREE.Mesh(geom, mat)
          mesh.name = m.name
          mesh.userData = { id: m.id, name: m.name }
          scene.add(mesh)

          if (isHopper) {
            geom.computeBoundingBox()
            if (geom.boundingBox) {
              const bb = geom.boundingBox
              const measured: HopperBounds = {
                minX: bb.min.x,
                maxX: bb.max.x,
                minY: bb.min.y,
                maxY: bb.max.y,
                minZ: bb.min.z,
                maxZ: bb.max.z,
              }
              const slot = matchHopperSlotFromBounds(measured)
              if (slot) {
                hopperBoundsRef.current[`${slot.line}-${slot.pos}`] = measured
              }
            }
          }
        })
        lastHopperSigRef.current = ''
      })
      .catch((err) => {
        if (!cancelled) {
          setCadError(`CAD Asset Error: ${err?.message || 'Unable to load real STEP assembly geometry'}`)
        }
      })

    const boxGeom = new THREE.BoxGeometry(17.2, 8.0, 14.15)
    const boxMap = new Map<string, THREE.Mesh>()
    for (let i = 1; i <= 6; i++) {
      const boxId = `BOX-0${i}`
      const boxMat = new THREE.MeshStandardMaterial({ color: '#f97316', metalness: 0.3, roughness: 0.4 })
      const b = new THREE.Mesh(boxGeom, boxMat)
      b.position.set(...DEFAULT_STORAGE_COORD)
      b.name = boxId
      scene.add(b)
      boxMap.set(boxId, b)
    }
    boxesRef.current = boxMap

    const ballsGroup = new THREE.Group()
    ballsGroup.name = 'AuthoritativeBalls'
    scene.add(ballsGroup)
    ballsGroupRef.current = ballsGroup

    const ballGeom = new THREE.SphereGeometry(HOPPER_BALL_BASE_RADIUS, 12, 12)
    ballGeomRef.current = ballGeom
    const maxBallsPerSku = 3 * INITIAL_HOPPER_CAPACITY
    const hopperInstancedMap: Record<string, THREE.InstancedMesh> = {}
    Object.entries(SKU_COLORS).forEach(([sku, hex]) => {
      const mat = new THREE.MeshPhysicalMaterial({
        color: hex,
        roughness: 0.08,
        metalness: 0.05,
        transparent: true,
        opacity: 0.9,
        transmission: 0.45,
      })
      ballMaterialsRef.current[sku] = mat
      const inst = new THREE.InstancedMesh(ballGeom, mat, maxBallsPerSku)
      inst.name = `FactoryHopperBalls-${sku}`
      inst.count = 0
      inst.frustumCulled = false
      scene.add(inst)
      hopperInstancedMap[sku] = inst
    })
    hopperBallMeshesRef.current = hopperInstancedMap
    lastHopperSigRef.current = ''

    const dummyObj = new THREE.Object3D()
    const syncHopperBalls = (hList?: any[]) => {
      const countsBySku: Record<string, Array<{ line: number; pos: number; count: number }>> = {
        P1: [],
        P2: [],
        P3: [],
        P4: [],
      }
      const sigParts: number[] = []
      for (let ln = 1; ln <= 3; ln++) {
        for (let pos = 1; pos <= 4; pos++) {
          const sku = `P${pos}`
          const hItem = Array.isArray(hList) ? hList.find((h: any) => h.line === ln && h.position === pos) : null
          const rawCount = typeof hItem?.available_balls === 'number' ? hItem.available_balls : INITIAL_HOPPER_CAPACITY
          const count = Math.max(0, Math.min(INITIAL_HOPPER_CAPACITY, Math.round(rawCount)))
          sigParts.push(count)
          countsBySku[sku].push({ line: ln, pos, count })
        }
      }
      const nextSig = sigParts.join(',')
      if (nextSig === lastHopperSigRef.current) return
      lastHopperSigRef.current = nextSig

      Object.entries(countsBySku).forEach(([sku, slots]) => {
        const inst = hopperBallMeshesRef.current[sku]
        if (!inst) return
        let idx = 0
        slots.forEach(({ line, pos, count }) => {
          const bounds = hopperBoundsRef.current[`${line}-${pos}`] ?? getDefaultHopperBounds(line, pos)
          const { scale, positions } = computeHopperBallLayout(bounds, count, {
            baseRadius: HOPPER_BALL_BASE_RADIUS,
            preferredScale: DEFAULT_HOPPER_BALL_SCALE,
          })
          for (let k = 0; k < positions.length && idx < maxBallsPerSku; k++) {
            const [bx, by, bz] = positions[k]
            dummyObj.position.set(bx, by, bz)
            dummyObj.scale.setScalar(scale)
            dummyObj.updateMatrix()
            inst.setMatrixAt(idx, dummyObj.matrix)
            idx += 1
          }
        })
        inst.count = idx
        inst.instanceMatrix.needsUpdate = true
      })
    }
    syncHopperBalls(simStateRef.current.hoppers)

    let animId: number
    const animate = () => {
      animId = requestAnimationFrame(animate)
      controls.update()

      const { boxes, active_balls, hoppers } = simStateRef.current
      syncHopperBalls(hoppers)
      boxes.forEach((bx) => {
        const mesh = boxesRef.current.get(bx.id)
        if (mesh) {
          mesh.position.set(bx.x_mm, bx.y_mm, bx.z_mm)
          const mat = mesh.material as THREE.MeshStandardMaterial
          if (bx.state === 'FILLING') mat.color.set('#fb923c')
          else if (bx.state === 'STORAGE') mat.color.set('#f59e0b')
          else mat.color.set('#f4f4f5')
        }
      })

      if (ballsGroupRef.current && ballGeomRef.current) {
        const group = ballsGroupRef.current
        while (group.children.length > 0) {
          group.remove(group.children[0])
        }

        active_balls.forEach((bl: any) => {
          const mat = ballMaterialsRef.current[bl.sku] || ballMaterialsRef.current.P1
          const sphere = new THREE.Mesh(ballGeomRef.current!, mat)
          const scaleFactor = (bl.diameter_mm || 3.0) / 3.0
          sphere.scale.setScalar(scaleFactor)
          sphere.position.set(bl.x_mm, bl.y_mm, bl.z_mm)
          group.add(sphere)
        })

        boxes.forEach((bx) => {
          if (bx.state === 'STORAGE' || !bx.contents) return
          let idx = 0
          Object.entries(bx.contents).forEach(([sku, count]) => {
            const mat = ballMaterialsRef.current[sku] || ballMaterialsRef.current.P1
            for (let k = 0; k < count; k++) {
              const col = idx % 5
              const row = Math.floor(idx / 5) % 4
              const layer = Math.floor(idx / 20)
              const sphere = new THREE.Mesh(ballGeomRef.current!, mat)
              sphere.position.set(bx.x_mm - 6 + col * 3.0, bx.y_mm - 2 + layer * 3.0, bx.z_mm - 4.5 + row * 3.0)
              group.add(sphere)
              idx++
            }
          })
        })
      }

      renderer.render(scene, camera)
    }
    animate()

    const raycaster = new THREE.Raycaster()
    const mouse = new THREE.Vector2()
    const handleClick = (event: MouseEvent) => {
      const rect = renderer.domElement.getBoundingClientRect()
      mouse.x = ((event.clientX - rect.left) / rect.width) * 2 - 1
      mouse.y = -((event.clientY - rect.top) / rect.height) * 2 + 1
      raycaster.setFromCamera(mouse, camera)
      const intersects = raycaster.intersectObjects(scene.children, false)
      if (intersects.length > 0 && intersects[0].object.name) {
        setSelectedComponent(intersects[0].object.name)
      }
    }
    renderer.domElement.addEventListener('click', handleClick)

    const resizeToContainer = () => {
      if (!container) return
      const w = container.clientWidth
      const h = container.clientHeight
      if (w > 0 && h > 0) {
        camera.aspect = w / h
        camera.updateProjectionMatrix()
        renderer.setSize(w, h)
      }
    }

    const observer = new ResizeObserver(resizeToContainer)
    observer.observe(container)
    window.addEventListener('resize', resizeToContainer)

    return () => {
      cancelled = true
      observer.disconnect()
      renderer.domElement.removeEventListener('click', handleClick)
      window.removeEventListener('resize', resizeToContainer)
      cancelAnimationFrame(animId)
      controls.dispose()
      renderer.dispose()
      if (container && renderer.domElement.parentNode === container) {
        container.removeChild(renderer.domElement)
      }
    }
  }, [])

  useEffect(() => {
    let active = true
    const fetchSimState = async () => {
      try {
        const data = await apiFetch<any>('/system/simulation/state')
        if (!active || !data) return
        simStateRef.current = {
          boxes: data.boxes || [],
          active_balls: data.active_balls || [],
          hoppers: data.hoppers || [],
        }
        const activeBoxes = (data.boxes || []).filter((b: SimBoxState) => b.state !== 'STORAGE').length
        setSimStats({
          activeBalls: data.active_balls_count || 0,
          activeBoxes,
          conserved: data.inventory_conservation !== false,
        })
      } catch {
        // Retain last known authoritative state
      }
    }

    fetchSimState()
    const intervalMs = systemRunning ? 150 : 2000
    const timer = setInterval(fetchSimState, intervalMs)
    return () => {
      active = false
      clearInterval(timer)
    }
  }, [systemRunning])

  const applyPreset = (key: string) => {
    setCameraPreset(key)
    const preset = PRESETS[key]
    if (cameraRef.current && controlsRef.current && preset) {
      cameraRef.current.position.set(...preset.position)
      controlsRef.current.target.set(...preset.target)
      controlsRef.current.update()
    }
  }

  return (
    <div className={`relative w-full ${heightClass} bg-[#050507] rounded-2xl overflow-hidden border border-white/10 shadow-2xl`}>
      <div ref={mountRef} className="w-full h-full cursor-grab active:cursor-grabbing" />

      <div className="absolute top-3 left-3 flex items-center gap-2.5 bg-[#0b0b0f]/90 backdrop-blur border border-white/10 px-3 py-1.5 rounded-xl text-xs font-mono">
        <span className={`w-2 h-2 rounded-full ${cadError ? 'bg-red-500' : 'bg-emerald-400 animate-pulse'}`} />
        <span className="font-semibold text-white">SolidWorks Production</span>
        <span className="text-zinc-600">|</span>
        <span className="text-orange-400">
          {cadError ? 'Asset Error' : meshCount > 0 ? `${meshCount} STEP Meshes` : 'Loading CAD…'}
        </span>
      </div>

      {cadError && (
        <div className="absolute inset-x-6 top-14 bg-red-950/95 border border-red-500/60 p-4 rounded-xl text-xs font-mono text-red-200">
          <div className="font-bold text-red-300 mb-1">Missing or Invalid Production CAD Asset</div>
          <div>{cadError}</div>
        </div>
      )}

      {selectedComponent && !cadError && (
        <div className="absolute top-14 left-3 bg-[#0b0b0f]/95 border border-orange-500/40 px-3 py-1.5 rounded-xl text-xs font-mono text-orange-300">
          Component: <span className="font-bold text-white">{selectedComponent}</span>
        </div>
      )}

      <div className="absolute top-3 right-3 hidden sm:flex items-center gap-1 bg-[#0b0b0f]/90 backdrop-blur border border-white/10 p-1 rounded-xl text-xs">
        {Object.entries(PRESETS).map(([key, p]) => (
          <button
            key={key}
            onClick={() => applyPreset(key)}
            className={`px-2.5 py-1 rounded-lg font-medium transition ${
              cameraPreset === key
                ? 'bg-orange-500 text-black font-semibold'
                : 'text-zinc-400 hover:bg-white/5 hover:text-white'
            }`}
          >
            {p.label}
          </button>
        ))}
      </div>

      <div className="absolute bottom-3 left-3 right-3 flex flex-wrap justify-between items-center gap-2 bg-[#0b0b0f]/90 backdrop-blur border border-white/10 px-4 py-2 rounded-xl text-[11px] font-mono text-zinc-400">
        <div className="flex flex-wrap items-center gap-4">
          <span>3 Lines · 12 Feeds · 1 Main + 3 Branches</span>
          <span className="text-orange-300">Boxes Active: {simStats.activeBoxes}/6</span>
          <span className="text-zinc-200">Transit Balls: {simStats.activeBalls}</span>
          <span className={simStats.conserved ? 'text-emerald-400' : 'text-red-400'}>
            {simStats.conserved ? 'Inventory Conserved' : 'Inventory Check'}
          </span>
        </div>
        <div className={systemRunning ? 'text-emerald-400 font-semibold' : 'text-zinc-500'}>
          {systemRunning ? 'LIVE AUTHORITATIVE SIM' : 'STATIONARY AT STORAGE'}
        </div>
      </div>
    </div>
  )
}
