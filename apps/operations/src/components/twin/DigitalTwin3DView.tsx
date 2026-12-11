import { useEffect, useRef, useState } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { getCadAssetUrl, apiFetch, WsConnectionStatus } from '../../api/client'
import {
  DEFAULT_HOPPER_BALL_SCALE,
  HOPPER_BALL_BASE_RADIUS,
  HopperBounds,
  INITIAL_HOPPER_CAPACITY,
  computeHopperBallLayout,
  getDefaultHopperBounds,
  matchHopperSlotFromBounds,
} from '../shared/hopperBallLayout'

import { CandidateRunSummary, ExecutionPipelineState, ViewportStatusTone, shortOrderLabel } from '../../utils/executionPlan'

interface DigitalTwin3DViewProps {
  twinData?: any
  hoppers?: Array<{ hopper_id: string; line: number; position: number; product: string; available_balls: number; capacity: number }>
  systemRunning?: boolean
  wsStatus?: WsConnectionStatus
  userRole?: string | null
  heightClass?: string
  modelTitle?: string
  modelSubtitle?: string
  modelRole?: 'DIGITAL_TWIN' | 'PRODUCTION'
  statusBadgeText?: string
  statusTone?: ViewportStatusTone
  showLineControls?: boolean
  pipeline?: ExecutionPipelineState | null
}

const DEFAULT_STORAGE_COORD: [number, number, number] = [121, -29, 28]

const SKU_COLORS: Record<string, string> = {
  P1: '#ef4444',
  P2: '#eab308',
  P3: '#3b82f6',
  P4: '#22c55e',
}

interface CameraPreset {
  label: string
  position: [number, number, number]
  target: [number, number, number]
}

const TWIN_PRESETS: Record<string, CameraPreset> = {
  overview: { label: 'Overview', position: [45, 210, 210], target: [35, -5, -47] },
  line1: { label: 'Line 1', position: [10, 95, 110], target: [10, -5, 10] },
  line2: { label: 'Line 2', position: [10, 95, 50], target: [10, -5, -47] },
  line3: { label: 'Line 3', position: [10, 95, -10], target: [10, -5, -104] },
  main_conveyor: { label: 'Main & Branches', position: [195, 85, -40], target: [105, -35, -47] },
}

export default function DigitalTwin3DView({
  twinData,
  hoppers = [],
  systemRunning = false,
  wsStatus = 'DISCONNECTED',
  userRole = 'viewer',
  heightClass = 'h-[540px]',
  modelTitle = '3D Digital Twin',
  modelSubtitle,
  modelRole,
  statusBadgeText,
  statusTone = 'idle',
  showLineControls = true,
  pipeline = null,
}: DigitalTwin3DViewProps) {
  const viewportRef = useRef<HTMLDivElement>(null)
  const mountRef = useRef<HTMLDivElement>(null)
  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null)
  const controlsRef = useRef<OrbitControls | null>(null)
  const resizeHandlerRef = useRef<(() => void) | null>(null)

  const [activePreset, setActivePreset] = useState<string>('overview')
  const [lastCommandResult, setLastCommandResult] = useState<string | null>(null)
  const [isSubmittingCmd, setIsSubmittingCmd] = useState(false)
  const [twinAssetError, setTwinAssetError] = useState<string | null>(null)
  const [meshCount, setMeshCount] = useState<number>(0)
  const [selectedAssetId, setSelectedAssetId] = useState<string | null>(null)
  const [showLabels, setShowLabels] = useState<boolean>(true)
  const [isNativeFullscreen, setIsNativeFullscreen] = useState<boolean>(false)
  const [isOverlayFullscreen, setIsOverlayFullscreen] = useState<boolean>(false)
  const [projectedLabels, setProjectedLabels] = useState<Array<{ id: string; text: string; x: number; y: number; condition: string }>>([])

  const isFullscreen = isNativeFullscreen || isOverlayFullscreen

  const boxesRef = useRef<Map<string, THREE.Mesh>>(new Map())
  const boxDisplayPosRef = useRef<Map<string, THREE.Vector3>>(new Map())
  const assetMeshesRef = useRef<Map<string, THREE.Mesh[]>>(new Map())
  const ballsGroupRef = useRef<THREE.Group | null>(null)
  const hopperBallMeshesRef = useRef<Record<string, THREE.InstancedMesh>>({})
  const hopperBoundsRef = useRef<Record<string, HopperBounds>>({})
  const lastHopperSigRef = useRef<string>('')
  const ballGeomRef = useRef<THREE.SphereGeometry | null>(null)
  const ballMaterialsRef = useRef<Record<string, THREE.MeshPhysicalMaterial>>({})
  const twinDataRef = useRef<any>(twinData)
  const hoppersRef = useRef<any[]>(hoppers)
  const showLabelsRef = useRef<boolean>(showLabels)

  useEffect(() => {
    twinDataRef.current = twinData
  }, [twinData])

  useEffect(() => {
    hoppersRef.current = hoppers
  }, [hoppers])

  useEffect(() => {
    showLabelsRef.current = showLabels
  }, [showLabels])

  useEffect(() => {
    if (!mountRef.current) return

    const width = mountRef.current.clientWidth || 800
    const height = mountRef.current.clientHeight || 520

    const scene = new THREE.Scene()
    scene.background = new THREE.Color('#09090b')

    const camera = new THREE.PerspectiveCamera(42, width / height, 1, 2000)
    camera.up.set(0, 1, 0)
    camera.position.set(...TWIN_PRESETS.overview.position)
    cameraRef.current = camera

    const renderer = new THREE.WebGLRenderer({ antialias: true })
    renderer.setSize(width, height)
    renderer.setPixelRatio(window.devicePixelRatio)
    mountRef.current.appendChild(renderer.domElement)

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.dampingFactor = 0.08
    controls.target.set(...TWIN_PRESETS.overview.target)
    controls.update()
    controlsRef.current = controls

    const dirLight = new THREE.DirectionalLight(0xffffff, 1.25)
    dirLight.position.set(80, 240, 140)
    scene.add(dirLight)
    const fillLight = new THREE.DirectionalLight(0xe4e4e7, 0.25)
    fillLight.position.set(-100, 120, -160)
    scene.add(fillLight)
    scene.add(new THREE.AmbientLight(0xffffff, 0.6))

    const grid = new THREE.GridHelper(320, 32, '#27272a', '#141417')
    grid.position.y = -46
    scene.add(grid)

    let cancelled = false
    setTwinAssetError(null)

    // Load exact aligned SolidWorks CAD geometry + mapping + asset definitions
    Promise.all([
      fetch(getCadAssetUrl('/cad-files/scenes/factory-real-geometry.json')).then(r => {
        if (!r.ok) throw new Error(`HTTP ${r.status} loading factory-real-geometry.json`)
        return r.json()
      }),
      fetch(getCadAssetUrl('/cad-files/cad_mapping.json')).then(r => {
        if (!r.ok) throw new Error(`HTTP ${r.status} loading cad_mapping.json`)
        return r.json()
      }),
      apiFetch<any>('/telemetry/assets').catch(() => null),
    ])
      .then(([geomData, mapData, assetMeta]) => {
        if (cancelled) return
        if (!geomData?.meshes?.length) {
          throw new Error('Twin CAD geometry contains 0 meshes')
        }

        // Map component_id -> canonical 19 asset_id
        const compToAsset: Record<string, string> = {}
        if (assetMeta?.definitions) {
          Object.values(assetMeta.definitions).forEach((def: any) => {
            ;(def.cad_component_ids || []).forEach((cid: string) => {
              compToAsset[cid] = def.asset_id
            })
          })
        }

        const compByIdx: Record<number, any> = {}
        ;(mapData?.components || []).forEach((c: any) => {
          compByIdx[c.mesh_index] = c
        })

        const assetMap = new Map<string, THREE.Mesh[]>()
        let loaded = 0

        geomData.meshes.forEach((m: any, idx: number) => {
          const comp = compByIdx[idx]
          const role = comp?.proposed_role || ''
          // Simplify minor nonfunctional housing shells only in Twin
          if (role === 'roller_housing' || role === 'dispenser_housing') {
            return
          }
          if (!m.positions || m.positions.length === 0) return

          const geom = new THREE.BufferGeometry()
          geom.setAttribute('position', new THREE.Float32BufferAttribute(m.positions, 3))
          if (m.normals?.length) {
            geom.setAttribute('normal', new THREE.Float32BufferAttribute(m.normals, 3))
          } else {
            geom.computeVertexNormals()
          }
          if (m.indices?.length) {
            geom.setIndex(m.indices)
          }

          const cid = comp?.component_id || m.id || `mesh-${idx}`
          const fallbackAsset =
            role === 'conveyor' && comp?.proposed_line
              ? `L${comp.proposed_line}_PRODUCT_CONVEYOR`
              : role === 'conveyor'
              ? 'MAIN_BOX_CONVEYOR'
              : ''
          const assetId = compToAsset[cid] || fallbackAsset

          let baseHex = '#475569'
          if (role === 'hopper') baseHex = '#64748b'
          else if (role === 'dispenser' || role === 'dispenser_shaft') baseHex = '#eab308'
          else if (role === 'chute') baseHex = '#94a3b8'
          else if (role === 'conveyor') baseHex = '#1e293b'

          const mat = new THREE.MeshStandardMaterial({
            color: baseHex,
            metalness: 0.2,
            roughness: 0.55,
            transparent: true,
            opacity: role === 'hopper' ? 0.55 : 0.9,
            side: THREE.DoubleSide,
          })

          const mesh = new THREE.Mesh(geom, mat)
          mesh.name = assetId || cid
          mesh.userData = { assetId: assetId || undefined, componentId: cid, role, baseHex }
          scene.add(mesh)
          loaded += 1

          if (role === 'hopper') {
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

          if (assetId) {
            const list = assetMap.get(assetId) || []
            list.push(mesh)
            assetMap.set(assetId, list)
          }
        })

        assetMeshesRef.current = assetMap
        lastHopperSigRef.current = ''
        setMeshCount(loaded)
      })
      .catch(err => {
        if (!cancelled) {
          setTwinAssetError(`Twin Geometry Error: ${err?.message || 'Unable to load aligned CAD meshes'}`)
        }
      })

    // Fleet of 6 boxes starting at identical storage coordinate [121, -29, 28]
    const boxGeom = new THREE.BoxGeometry(17.2, 8.0, 14.15)
    const boxMap = new Map<string, THREE.Mesh>()
    const posMap = new Map<string, THREE.Vector3>()
    for (let i = 1; i <= 6; i++) {
      const boxId = `BOX-0${i}`
      const boxMat = new THREE.MeshStandardMaterial({
        color: '#f59e0b',
        metalness: 0.3,
        roughness: 0.4,
        transparent: true,
        opacity: 0.95,
      })
      const b = new THREE.Mesh(boxGeom, boxMat)
      b.position.set(...DEFAULT_STORAGE_COORD)
      b.name = boxId
      b.userData = { boxId }
      scene.add(b)
      boxMap.set(boxId, b)
      posMap.set(boxId, new THREE.Vector3(...DEFAULT_STORAGE_COORD))
    }
    boxesRef.current = boxMap
    boxDisplayPosRef.current = posMap

    // Observed balls group (3 mm glass-marble balls driven exclusively from telemetry)
    const ballsGroup = new THREE.Group()
    scene.add(ballsGroup)
    ballsGroupRef.current = ballsGroup

    const ballGeom = new THREE.SphereGeometry(HOPPER_BALL_BASE_RADIUS, 10, 10)
    ballGeomRef.current = ballGeom
    const maxBallsPerSku = 3 * INITIAL_HOPPER_CAPACITY
    const hopperInstancedMap: Record<string, THREE.InstancedMesh> = {}
    Object.entries(SKU_COLORS).forEach(([sku, hex]) => {
      const mat = new THREE.MeshPhysicalMaterial({
        color: hex,
        roughness: 0.08,
        metalness: 0.05,
        transparent: true,
        opacity: 0.88,
      })
      ballMaterialsRef.current[sku] = mat
      const inst = new THREE.InstancedMesh(ballGeom, mat, maxBallsPerSku)
      inst.name = `HopperBalls-${sku}`
      inst.count = 0
      inst.frustumCulled = false
      scene.add(inst)
      hopperInstancedMap[sku] = inst
    })
    hopperBallMeshesRef.current = hopperInstancedMap
    lastHopperSigRef.current = ''

    const dummyObj = new THREE.Object3D()
    const syncHopperBalls = (td: any, hList: any[]) => {
      const assetsTwin = td?.assets || {}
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
          const feedAid = `L${ln}_${sku}_FEED`
          const twinLevel = assetsTwin?.[feedAid]?.hopper_level
          const hItem = Array.isArray(hList) ? hList.find((h: any) => h.line === ln && h.position === pos) : null
          const rawCount =
            typeof twinLevel === 'number'
              ? twinLevel
              : typeof hItem?.available_balls === 'number'
              ? hItem.available_balls
              : INITIAL_HOPPER_CAPACITY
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

    // Populate stocked hopper balls immediately on initial mount before first telemetry frame
    syncHopperBalls(twinDataRef.current, hoppersRef.current)

    // Raycaster for clicking any asset or box
    const raycaster = new THREE.Raycaster()
    const mouse = new THREE.Vector2()
    const handleClick = (event: MouseEvent) => {
      if (!mountRef.current) return
      const rect = mountRef.current.getBoundingClientRect()
      mouse.x = ((event.clientX - rect.left) / rect.width) * 2 - 1
      mouse.y = -((event.clientY - rect.top) / rect.height) * 2 + 1
      raycaster.setFromCamera(mouse, camera)
      const intersects = raycaster.intersectObjects(scene.children, false)
      if (intersects.length > 0) {
        const hit = intersects[0].object
        if (hit.userData?.assetId) {
          setSelectedAssetId(hit.userData.assetId)
        } else if (hit.userData?.boxId) {
          setSelectedAssetId(hit.userData.boxId)
        }
      }
    }
    const domElem = renderer.domElement
    domElem.addEventListener('click', handleClick)

    // Render loop driven strictly by observed telemetry (smooth display-only lerp, NO fake production timer)
    let animId: number
    let frameTick = 0
    const anchorCoords: Array<{ id: string; text: string; pos: THREE.Vector3 }> = [
      { id: 'L1_PRODUCT_CONVEYOR', text: 'L1', pos: new THREE.Vector3(-85, 12, 10) },
      { id: 'L2_PRODUCT_CONVEYOR', text: 'L2', pos: new THREE.Vector3(-85, 12, -47) },
      { id: 'L3_PRODUCT_CONVEYOR', text: 'L3', pos: new THREE.Vector3(-85, 12, -104) },
      { id: 'MAIN_BOX_CONVEYOR', text: 'MAIN', pos: new THREE.Vector3(121, -20, 32) },
    ]

    const animate = () => {
      animId = requestAnimationFrame(animate)
      controls.update()
      frameTick += 1

      const td = twinDataRef.current
      const assetsTwin = td?.assets || {}
      syncHopperBalls(td, hoppersRef.current)

      // Color asset meshes strictly from observed Twin condition (5-color discipline)
      assetMeshesRef.current.forEach((meshes, aid) => {
        const aState = assetsTwin[aid]
        const cond = aState?.condition || 'HEALTHY'
        meshes.forEach((mesh) => {
          const mat = mesh.material as THREE.MeshStandardMaterial
          const baseHex = mesh.userData?.baseHex || '#475569'
          if (cond === 'SENSOR_LOST') {
            mat.color.set('#f97316')
            mat.opacity = 0.45
          } else if (cond === 'STALE' || cond === 'UNCERTAIN') {
            mat.color.set('#eab308')
            mat.opacity = 0.55
          } else if (
            cond === 'PROTECTED_STOP' ||
            cond === 'TRIPPED' ||
            cond === 'UNAVAILABLE' ||
            cond === 'CRITICAL'
          ) {
            mat.color.set('#ef4444')
            mat.opacity = 0.92
          } else if (cond === 'DEGRADED' || cond === 'WARNING' || cond === 'ERROR') {
            mat.color.set('#f97316')
            mat.opacity = 0.88
          } else {
            mat.color.set(baseHex)
            mat.opacity = mesh.userData?.role === 'hopper' ? 0.55 : 0.9
          }
        })
      })

      // Update observed boxes with display-only smoothing
      if (td && Array.isArray(td.observed_boxes)) {
        td.observed_boxes.forEach((bx: any) => {
          const mesh = boxesRef.current.get(bx.id)
          const disp = boxDisplayPosRef.current.get(bx.id)
          if (mesh && disp) {
            const targetVec = new THREE.Vector3(bx.x_mm, bx.y_mm, bx.z_mm)
            // Instant snap on storage reset, smooth display interpolation in transit
            if (bx.state === 'STORAGE' || disp.distanceTo(targetVec) > 60) {
              disp.copy(targetVec)
            } else {
              disp.lerp(targetVec, 0.35)
            }
            mesh.position.copy(disp)
            const mat = mesh.material as THREE.MeshStandardMaterial
            if (bx.observation_quality === 'UNCERTAIN') {
              mat.color.set('#eab308')
              mat.opacity = 0.55
            } else if (bx.state === 'FILLING') {
              mat.color.set('#ea580c')
              mat.opacity = 0.95
            } else if (bx.state === 'STORAGE') {
              mat.color.set('#eab308')
              mat.opacity = 0.95
            } else {
              mat.color.set('#fb923c')
              mat.opacity = 0.95
            }
          }
        })
      }

      // Observed active balls (transit balls + packed balls inside active boxes)
      if (ballsGroupRef.current && ballGeomRef.current && td) {
        const group = ballsGroupRef.current
        while (group.children.length > 0) {
          group.remove(group.children[0])
        }
        const obsBalls = Array.isArray(td.observed_active_balls) ? td.observed_active_balls : []
        obsBalls.forEach((bl: any) => {
          const mat = ballMaterialsRef.current[bl.sku] || ballMaterialsRef.current.P1
          const sphere = new THREE.Mesh(ballGeomRef.current!, mat)
          sphere.position.set(bl.x_mm, bl.y_mm, bl.z_mm)
          group.add(sphere)
        })
        if (Array.isArray(td.observed_boxes)) {
          td.observed_boxes.forEach((bx: any) => {
            if (bx.state === 'STORAGE' || !bx.contents) return
            const disp = boxDisplayPosRef.current.get(bx.id)
            const bxPos = disp || new THREE.Vector3(bx.x_mm, bx.y_mm, bx.z_mm)
            let idx = 0
            Object.entries(bx.contents).forEach(([sku, count]) => {
              const mat = ballMaterialsRef.current[sku] || ballMaterialsRef.current.P1
              for (let k = 0; k < Number(count); k++) {
                const col = idx % 5
                const row = Math.floor(idx / 5) % 4
                const layer = Math.floor(idx / 20)
                const sphere = new THREE.Mesh(ballGeomRef.current!, mat)
                sphere.position.set(
                  bxPos.x - 6 + col * 3.0,
                  bxPos.y - 2 + layer * 3.0,
                  bxPos.z - 4.5 + row * 3.0
                )
                group.add(sphere)
                idx += 1
              }
            })
          })
        }
      }

      // Project crisp minimal labels every 8 frames
      if (showLabelsRef.current && frameTick % 8 === 0 && mountRef.current) {
        const w = mountRef.current.clientWidth
        const h = mountRef.current.clientHeight
        const nextLabels = anchorCoords.map(a => {
          const p = a.pos.clone().project(camera)
          return {
            id: a.id,
            text: a.text,
            x: (p.x * 0.5 + 0.5) * w,
            y: (-p.y * 0.5 + 0.5) * h,
            condition: assetsTwin[a.id]?.condition || 'HEALTHY',
          }
        }).filter(l => l.x > 20 && l.x < w - 20 && l.y > 20 && l.y < h - 40)
        setProjectedLabels(nextLabels)
      }

      renderer.render(scene, camera)
    }
    animate()

    const handleResize = () => {
      if (!mountRef.current) return
      const w = mountRef.current.clientWidth
      const h = mountRef.current.clientHeight
      if (w > 0 && h > 0) {
        camera.aspect = w / h
        camera.updateProjectionMatrix()
        renderer.setSize(w, h)
      }
    }
    resizeHandlerRef.current = handleResize
    const resizeObs = new ResizeObserver(handleResize)
    resizeObs.observe(mountRef.current)
    window.addEventListener('resize', handleResize)

    return () => {
      cancelled = true
      resizeHandlerRef.current = null
      resizeObs.disconnect()
      domElem.removeEventListener('click', handleClick)
      window.removeEventListener('resize', handleResize)
      cancelAnimationFrame(animId)
      controls.dispose()
      renderer.dispose()
      if (mountRef.current && renderer.domElement) {
        mountRef.current.removeChild(renderer.domElement)
      }
    }
  }, [])

  // Sync browser Fullscreen API + Escape key for overlay fallback + clean Three.js resize
  useEffect(() => {
    const onFullscreenChange = () => {
      const active = Boolean(document.fullscreenElement && document.fullscreenElement === viewportRef.current)
      setIsNativeFullscreen(active)
      if (!active) setIsOverlayFullscreen(false)
      requestAnimationFrame(() => resizeHandlerRef.current?.())
      setTimeout(() => resizeHandlerRef.current?.(), 60)
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && isOverlayFullscreen) {
        setIsOverlayFullscreen(false)
      }
    }
    document.addEventListener('fullscreenchange', onFullscreenChange)
    window.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('fullscreenchange', onFullscreenChange)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [isOverlayFullscreen])

  useEffect(() => {
    resizeHandlerRef.current?.()
    const raf = requestAnimationFrame(() => resizeHandlerRef.current?.())
    const t = setTimeout(() => resizeHandlerRef.current?.(), 80)
    return () => {
      cancelAnimationFrame(raf)
      clearTimeout(t)
    }
  }, [isFullscreen])

  const toggleFullscreen = async () => {
    if (isFullscreen) {
      if (document.fullscreenElement) {
        await document.exitFullscreen().catch(() => {})
      }
      setIsNativeFullscreen(false)
      setIsOverlayFullscreen(false)
      return
    }
    const el = viewportRef.current
    if (el && typeof el.requestFullscreen === 'function') {
      try {
        await el.requestFullscreen()
        setIsNativeFullscreen(true)
        return
      } catch {
        // Fallback to clean full-viewport overlay when native fullscreen is blocked
      }
    }
    setIsOverlayFullscreen(true)
  }

  const applyPreset = (key: string) => {
    setActivePreset(key)
    const p = TWIN_PRESETS[key]
    if (p && cameraRef.current && controlsRef.current) {
      cameraRef.current.position.set(...p.position)
      controlsRef.current.target.set(...p.target)
      controlsRef.current.update()
    }
  }

  const sendTwinCommand = async (commandType: string, target?: string) => {
    setIsSubmittingCmd(true)
    try {
      const res = await apiFetch<any>('/twin/command', {
        method: 'POST',
        body: JSON.stringify({ command_type: commandType, target }),
      })
      setLastCommandResult(`ACK ${res.command_id}: ${res.command_type} -> ${res.status}`)
      setTimeout(() => setLastCommandResult(null), 6000)
    } catch (err: any) {
      setLastCommandResult(`REJECTED: ${err.message}`)
      setTimeout(() => setLastCommandResult(null), 6000)
    } finally {
      setIsSubmittingCmd(false)
    }
  }

  const sensorSummary = twinData?.sensor_health_summary
  const hasSensorIssue = sensorSummary && !sensorSummary.all_sensors_healthy
  const selectedAsset = selectedAssetId ? twinData?.assets?.[selectedAssetId] : null
  const selectedBox = selectedAssetId?.startsWith('BOX-')
    ? (twinData?.observed_boxes || []).find((b: any) => b.id === selectedAssetId)
    : null
  const canCommand = (userRole === 'operator' || userRole === 'admin') && showLineControls

  const borderAccentClass =
    modelRole === 'DIGITAL_TWIN'
      ? statusTone === 'twin_active'
        ? 'border-cyan-500/75 ring-1 ring-cyan-500/25'
        : 'border-cyan-500/30'
      : modelRole === 'PRODUCTION'
      ? statusTone === 'prod_active'
        ? 'border-green-500/60 ring-1 ring-green-500/20'
        : statusTone === 'holding'
        ? 'border-amber-500/45'
        : 'border-[#27272A]'
      : 'border-[#27272A]'

  const badgeStyleClass =
    statusTone === 'twin_active'
      ? 'bg-cyan-950/85 border-cyan-500/60 text-cyan-200'
      : statusTone === 'prod_active'
      ? 'bg-green-950/85 border-green-500/60 text-green-300'
      : statusTone === 'holding'
      ? 'bg-amber-950/85 border-amber-500/50 text-amber-200'
      : statusTone === 'standby'
      ? 'bg-zinc-900/90 border-cyan-500/35 text-cyan-300'
      : 'bg-[#09090B]/90 border-[#27272A] text-zinc-400'

  const streamLabel =
    modelRole === 'DIGITAL_TWIN'
      ? statusTone === 'twin_active'
        ? 'SIMULATING'
        : statusTone === 'standby'
        ? 'STANDBY'
        : 'IDLE'
      : modelRole === 'PRODUCTION'
      ? statusTone === 'prod_active'
        ? '10 Hz EXECUTING'
        : statusTone === 'holding'
        ? 'HOLDING'
        : systemRunning
        ? 'READY'
        : 'IDLE'
      : systemRunning
      ? '10 Hz STREAM'
      : 'IDLE'

  const activeTrialRun: CandidateRunSummary | null =
    modelRole === 'DIGITAL_TWIN' && pipeline?.stage === 'TWIN_SIMULATING'
      ? (pipeline.candidate_runs || []).find(
          (r) =>
            (pipeline.active_candidate && r.agent === pipeline.active_candidate) ||
            r.status === 'SIMULATING',
        ) || null
      : null

  return (
    <div className="space-y-4">
      <div
        ref={viewportRef}
        className={
          isOverlayFullscreen
            ? 'fixed inset-0 z-50 w-screen h-screen bg-[#09090B] overflow-hidden'
            : `relative w-full ${isNativeFullscreen ? 'h-screen w-screen rounded-none' : `${heightClass} rounded-2xl border ${borderAccentClass}`} bg-[#09090B] overflow-hidden shadow-2xl`
        }
      >
        <div ref={mountRef} className="w-full h-full cursor-grab active:cursor-grabbing" />

        {/* Clean Asset Labels */}
        {showLabels && projectedLabels.map(lbl => (
          <button
            key={lbl.id}
            onClick={() => setSelectedAssetId(lbl.id)}
            style={{ left: `${lbl.x}px`, top: `${lbl.y}px` }}
            className={`absolute -translate-x-1/2 -translate-y-1/2 px-2 py-0.5 rounded-full text-[10px] font-mono font-bold border backdrop-blur transition ${
              lbl.condition === 'PROTECTED_STOP' ||
              lbl.condition === 'TRIPPED' ||
              lbl.condition === 'UNAVAILABLE' ||
              lbl.condition === 'CRITICAL'
                ? 'bg-red-950/90 border-red-500 text-red-200'
                : lbl.condition === 'DEGRADED' || lbl.condition === 'WARNING' || lbl.condition === 'ERROR' || lbl.condition === 'SENSOR_LOST'
                ? 'bg-orange-950/90 border-orange-500 text-orange-200'
                : lbl.condition === 'STALE' || lbl.condition === 'UNCERTAIN'
                ? 'bg-yellow-950/90 border-yellow-500 text-yellow-200'
                : 'bg-[#111113]/90 border-[#27272A] text-zinc-200 hover:border-zinc-400'
            }`}
          >
            {lbl.text}
          </button>
        ))}

        {/* Top Overlay Row (Non-overlapping flex wrap for side-by-side & fullscreen) */}
        <div className="absolute top-3 inset-x-3 flex flex-wrap items-start justify-between gap-2 pointer-events-none">
          {/* Header Overlay */}
          <div className="pointer-events-auto bg-[#111113]/95 backdrop-blur border border-[#27272A] px-3 py-1.5 rounded-xl text-xs font-mono flex flex-wrap items-center gap-2 max-w-full">
            <span className={`w-2 h-2 rounded-full shrink-0 ${
              twinAssetError ? 'bg-red-500' :
              statusTone === 'twin_active' ? 'bg-cyan-400 animate-pulse' :
              statusTone === 'prod_active' ? 'bg-green-500 animate-pulse' :
              statusTone === 'holding' ? 'bg-amber-400' :
              wsStatus === 'STALE' || hasSensorIssue ? 'bg-yellow-400 animate-pulse' :
              wsStatus === 'CONNECTED' ? 'bg-green-500' : 'bg-zinc-400'
            }`}></span>
            <div className="flex flex-col leading-tight">
              <span className="text-[#FAFAFA] font-bold tracking-wide">{modelTitle}</span>
              {modelSubtitle && (
                <span className="text-[10px] text-zinc-400">{modelSubtitle}</span>
              )}
            </div>
            {statusBadgeText && (
              <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold border ${badgeStyleClass}`}>
                {statusBadgeText}
              </span>
            )}
            <span className="text-zinc-600 hidden sm:inline">|</span>
            <span className="text-zinc-400 hidden sm:inline text-[11px]">
              {meshCount > 0 ? `${meshCount} Meshes` : 'Loading…'}
            </span>
          </div>

          {/* Camera Presets + Labels Toggle + Fullscreen Button */}
          <div className="pointer-events-auto flex items-center gap-1 bg-[#111113]/95 backdrop-blur border border-[#27272A] p-1 rounded-xl text-xs">
            <div className="hidden 2xl:flex items-center gap-1">
              {Object.entries(TWIN_PRESETS).map(([k, p]) => (
                <button
                  key={k}
                  onClick={() => applyPreset(k)}
                  className={`px-2 py-1 rounded-lg font-medium transition ${
                    activePreset === k ? 'bg-[#FAFAFA] text-[#09090B] font-semibold' : 'text-zinc-400 hover:text-white hover:bg-[#1C1C20]'
                  }`}
                >
                  {p.label}
                </button>
              ))}
            </div>
            <button
              onClick={() => setShowLabels(v => !v)}
              className={`px-2.5 py-1 rounded-lg font-mono text-[11px] 2xl:border-l 2xl:border-[#27272A] 2xl:ml-1 transition ${
                showLabels ? 'bg-[#1C1C20] text-[#FAFAFA]' : 'text-zinc-500 hover:text-zinc-300'
              }`}
            >
              Labels
            </button>
            <button
              type="button"
              onClick={toggleFullscreen}
              title={isFullscreen ? 'Exit Fullscreen (Esc)' : `Enter Fullscreen (${modelTitle})`}
              aria-label={isFullscreen ? 'Exit Fullscreen' : `Enter Fullscreen ${modelTitle}`}
              className={`px-2.5 py-1 rounded-lg font-mono text-[11px] border-l border-[#27272A] ml-1 flex items-center gap-1.5 transition ${
                isFullscreen
                  ? 'bg-[#FAFAFA] text-[#09090B] font-semibold'
                  : 'text-zinc-300 hover:text-white hover:bg-[#1C1C20]'
              }`}
            >
              <svg className="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2}>
                {isFullscreen ? (
                  <path strokeLinecap="round" strokeLinejoin="round" d="M9 9V4.5M9 9H4.5M9 9L3.75 3.75M15 9h4.5M15 9V4.5M15 9l5.25-5.25M9 15H4.5M9 15v4.5M9 15l-5.25 5.25M15 15h4.5M15 15v4.5m0-4.5l5.25 5.25" />
                ) : (
                  <path strokeLinecap="round" strokeLinejoin="round" d="M3.75 3.75v4.5m0-4.5h4.5m-4.5 0L9 9M3.75 20.25v-4.5m0 4.5h4.5m-4.5 0L9 15M20.25 3.75h-4.5m4.5 0v4.5m0-4.5L15 9m5.25 11.25h-4.5m4.5 0v-4.5m0 4.5L15 15" />
                )}
              </svg>
              <span>{isFullscreen ? 'Exit (Esc)' : 'Fullscreen'}</span>
            </button>
          </div>
        </div>

        {/* Active Twin Trial Order-to-Line Routing Readout */}
        {activeTrialRun && Array.isArray(activeTrialRun.line_assignments) && activeTrialRun.line_assignments.length > 0 && (
          <div className="pointer-events-none absolute top-14 left-3 bg-[#111113]/92 backdrop-blur border border-cyan-500/40 px-3 py-2 rounded-xl text-[10px] font-mono text-zinc-200 max-w-md space-y-1 shadow-lg">
            <div className="flex items-center justify-between gap-3 text-cyan-300 font-bold uppercase tracking-wider">
              <span>
                Trial {pipeline?.candidate_index ?? 1}/{pipeline?.candidate_total ?? 2}:{' '}
                {activeTrialRun.label || activeTrialRun.agent}
              </span>
              {activeTrialRun.projected_makespan_s != null && (
                <span className="text-zinc-300">{Number(activeTrialRun.projected_makespan_s).toFixed(1)}s</span>
              )}
            </div>
            <div className="flex flex-wrap gap-1.5">
              {activeTrialRun.line_assignments.map((la) => (
                <span
                  key={la.order_id}
                  className="px-2 py-0.5 rounded bg-[#09090B] border border-[#27272A] text-zinc-200"
                >
                  {shortOrderLabel(la.order_id)} →{' '}
                  <strong className="text-cyan-300">
                    {la.lines && la.lines.length > 0 ? la.lines.map((ln) => `L${ln}`).join('→') : '—'}
                  </strong>
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Stale / Sensor Lost Honest Banner */}
        {(hasSensorIssue || wsStatus === 'STALE' || wsStatus === 'RECONNECTING') && (
          <div className="absolute top-14 left-3 bg-yellow-950/90 border border-yellow-500/70 px-3.5 py-2 rounded-xl text-xs font-mono text-yellow-200 max-w-lg">
            <strong>SENSOR UNCERTAINTY:</strong>{' '}
            {wsStatus === 'STALE' ? 'WebSocket telemetry stale (>5s). ' : ''}
            {sensorSummary?.lost_assets?.length > 0 ? `Lost: ${sensorSummary.lost_assets.join(', ')}. ` : ''}
            {sensorSummary?.stale_assets?.length > 0 ? `Stale: ${sensorSummary.stale_assets.join(', ')}. ` : ''}
            Twin refuses to fabricate hidden ground truth.
          </div>
        )}

        {twinAssetError && (
          <div className="absolute inset-x-8 top-24 bg-red-950/95 border border-red-600/80 p-3 rounded-xl text-xs font-mono text-red-200">
            {twinAssetError}
          </div>
        )}

        {lastCommandResult && (
          <div className="absolute top-24 left-3 bg-[#141417]/95 border border-[#3F3F46] px-3.5 py-1.5 rounded-xl text-xs font-mono text-zinc-200 shadow-lg">
            {lastCommandResult}
          </div>
        )}

        {/* Selected Asset / Box Inspector */}
        {(selectedAsset || selectedBox) && (
          <div className="absolute top-16 right-3 w-72 bg-[#111113]/95 border border-[#27272A] rounded-xl p-3.5 text-xs font-mono space-y-2 shadow-2xl">
            <div className="flex justify-between items-center border-b border-[#27272A] pb-2">
              <span className="font-bold text-[#FAFAFA]">{selectedAssetId}</span>
              <button onClick={() => setSelectedAssetId(null)} className="text-zinc-500 hover:text-white">✕</button>
            </div>
            {selectedAsset && (
              <div className="space-y-1 text-[11px]">
                <div className="text-zinc-300">{selectedAsset.name}</div>
                <div className="flex justify-between"><span className="text-zinc-500">Observed Cond:</span><span className="text-white">{selectedAsset.condition}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Health:</span><span className="text-green-400">{selectedAsset.health_score != null ? `${Number(selectedAsset.health_score).toFixed(1)}%` : 'MISSING'}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Temperature:</span><span>{selectedAsset.temperature_c != null ? `${Number(selectedAsset.temperature_c).toFixed(1)} °C` : 'MISSING'} ({selectedAsset.temperature_quality})</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Vibration:</span><span>{selectedAsset.vibration_mms != null ? `${Number(selectedAsset.vibration_mms).toFixed(2)} mm/s` : 'MISSING'}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Current:</span><span>{selectedAsset.current_amps != null ? `${Number(selectedAsset.current_amps).toFixed(2)} A` : 'MISSING'}</span></div>
              </div>
            )}
            {selectedBox && (
              <div className="space-y-1 text-[11px]">
                <div className="flex justify-between"><span className="text-zinc-500">State:</span><span className="text-white">{selectedBox.state}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Node:</span><span>{selectedBox.current_node}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Fill:</span><span>{selectedBox.fill_count} / {selectedBox.capacity}</span></div>
                <div className="flex justify-between"><span className="text-zinc-500">Observation:</span><span>{selectedBox.observation_quality || 'FRESH'}</span></div>
              </div>
            )}
          </div>
        )}

        {/* Bottom Control & Status Bar (No manual Emergency Stop button) */}
        <div className="absolute bottom-3 left-3 right-3 bg-[#111113]/95 backdrop-blur border border-[#27272A] p-2.5 rounded-xl flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-zinc-500 font-semibold uppercase text-[10px] tracking-wider">
              {modelRole === 'DIGITAL_TWIN'
                ? 'Virtual Sandbox:'
                : canCommand
                ? 'Floor Controls:'
                : 'Read-Only View:'}
            </span>
            {canCommand && (
              <>
                <button
                  onClick={() => sendTwinCommand('PAUSE_LINE', 'line-1')}
                  disabled={isSubmittingCmd}
                  className="px-2.5 py-1 rounded bg-[#09090B] border border-[#27272A] hover:border-[#3F3F46] hover:bg-[#1C1C20] text-zinc-200 font-medium transition disabled:opacity-50"
                >
                  Pause Line 1
                </button>
                <button
                  onClick={() => sendTwinCommand('RESUME_LINE', 'line-1')}
                  disabled={isSubmittingCmd}
                  className="px-2.5 py-1 rounded bg-[#09090B] border border-[#27272A] hover:border-[#3F3F46] hover:bg-[#1C1C20] text-zinc-200 font-medium transition disabled:opacity-50"
                >
                  Resume Line 1
                </button>
              </>
            )}
            <span className="text-[11px] text-zinc-500 hidden sm:inline ml-1">Drag to orbit · Scroll to zoom · Click asset</span>
          </div>

          <div className="font-mono text-[11px] text-zinc-400">
            Active Boxes: <strong className="text-white">{twinData?.observed_box_count ?? 0}</strong> / 6
            <span
              className={`ml-2.5 ${
                statusTone === 'twin_active'
                  ? 'text-cyan-300'
                  : statusTone === 'prod_active'
                  ? 'text-green-400'
                  : statusTone === 'holding'
                  ? 'text-amber-300'
                  : 'text-zinc-500'
              }`}
            >
              ({streamLabel})
            </span>
          </div>
        </div>
      </div>
    </div>
  )
}
