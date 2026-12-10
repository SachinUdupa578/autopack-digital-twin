export interface HopperBounds {
  minX: number
  maxX: number
  minY: number
  maxY: number
  minZ: number
  maxZ: number
}

export const HOPPER_X_BY_POS: Record<number, number> = { 1: -60, 2: -20, 3: 20, 4: 60 }
export const LINE_Z_BY_NUM: Record<number, number> = { 1: 10, 2: -47, 3: -104 }
export const INITIAL_HOPPER_CAPACITY = 294

export const HOPPER_BALL_BASE_RADIUS = 1.5
export const DEFAULT_HOPPER_BALL_SCALE = 0.9

// Canonical SolidWorks STEP hopper geometry (millimeters, relative to hopper base center):
// - Outer bounding box: 30 x 40 x 30 (y = 40..80, half-width = 15)
// - Vertical throat (local y 0..15.4684): inner half-width = 2.0
// - Tapered funnel (local y 15.4684..25.4684): linear from 2.0 to 14.0
// - Upper bin (local y 25.4684..40.0): inner half-width = 14.0
const REF_WIDTH_X = 30.0
const REF_HEIGHT_Y = 40.0
const REF_WIDTH_Z = 30.0
const REF_DEFAULT_MIN_Y = 40.0
const NECK_TOP_LOCAL_Y = 15.4684
const FUNNEL_TOP_LOCAL_Y = 25.4684
const FUNNEL_HEIGHT_LOCAL = FUNNEL_TOP_LOCAL_Y - NECK_TOP_LOCAL_Y
const NECK_INNER_HALF = 2.0
const BIN_INNER_HALF = 14.0

export function getDefaultHopperBounds(line: number, pos: number): HopperBounds {
  const cx = HOPPER_X_BY_POS[pos] ?? 0
  const cz = LINE_Z_BY_NUM[line] ?? 10
  return {
    minX: cx - REF_WIDTH_X / 2,
    maxX: cx + REF_WIDTH_X / 2,
    minY: REF_DEFAULT_MIN_Y,
    maxY: REF_DEFAULT_MIN_Y + REF_HEIGHT_Y,
    minZ: cz - REF_WIDTH_Z / 2,
    maxZ: cz + REF_WIDTH_Z / 2,
  }
}

export function matchHopperSlotFromBounds(bounds: HopperBounds): { line: number; pos: number } | null {
  const cx = (bounds.minX + bounds.maxX) / 2
  const cz = (bounds.minZ + bounds.maxZ) / 2

  let bestPos: number | null = null
  let bestDx = Infinity
  for (const [posStr, hx] of Object.entries(HOPPER_X_BY_POS)) {
    const dx = Math.abs(cx - hx)
    if (dx < bestDx) {
      bestDx = dx
      bestPos = Number(posStr)
    }
  }

  let bestLine: number | null = null
  let bestDz = Infinity
  for (const [lineStr, lz] of Object.entries(LINE_Z_BY_NUM)) {
    const dz = Math.abs(cz - lz)
    if (dz < bestDz) {
      bestDz = dz
      bestLine = Number(lineStr)
    }
  }

  if (bestPos === null || bestLine === null || bestDx > 8 || bestDz > 8) {
    return null
  }
  return { line: bestLine, pos: bestPos }
}

function getSafeInnerHalfWidth(
  worldY: number,
  yBottom: number,
  sy: number,
  axisScale: number,
  clearance: number
): number {
  const localY = (worldY - yBottom) / sy
  const neckSafe = NECK_INNER_HALF * axisScale - clearance
  if (localY <= NECK_TOP_LOCAL_Y) {
    return neckSafe
  }

  const upperSafe = BIN_INNER_HALF * axisScale - clearance
  const slope = ((BIN_INNER_HALF - NECK_INNER_HALF) * axisScale) / (FUNNEL_HEIGHT_LOCAL * sy)
  const invCos = Math.hypot(1, slope)
  const funnelWallHalf = NECK_INNER_HALF * axisScale + slope * ((localY - NECK_TOP_LOCAL_Y) * sy)
  const funnelSafe = funnelWallHalf - invCos * clearance

  const safe = Math.min(upperSafe, funnelSafe)
  // At the bottom corner of the taper, a centered ball (dx=0) remains >= neckSafe from the wall.
  if (safe < 0 && neckSafe >= 0) {
    return 0
  }
  return safe
}

function buildSlotsForScale(
  bounds: HopperBounds,
  scale: number,
  baseRadius: number,
  safetyMargin: number
): Array<[number, number, number]> {
  const widthX = bounds.maxX - bounds.minX
  const heightY = bounds.maxY - bounds.minY
  const widthZ = bounds.maxZ - bounds.minZ
  if (widthX <= 0 || heightY <= 0 || widthZ <= 0) {
    return []
  }

  const sx = widthX / REF_WIDTH_X
  const sy = heightY / REF_HEIGHT_Y
  const sz = widthZ / REF_WIDTH_Z
  const cx = (bounds.minX + bounds.maxX) / 2
  const cz = (bounds.minZ + bounds.maxZ) / 2
  const yBottom = bounds.minY
  const yTop = bounds.maxY

  const radius = baseRadius * scale
  const clearance = radius + safetyMargin
  const pitch = radius * 2.04

  const yStart = yBottom + clearance
  const yEnd = yTop - clearance
  if (yStart > yEnd) {
    return []
  }

  const slots: Array<[number, number, number]> = []
  for (let y = yStart; y <= yEnd + 1e-6; y += pitch) {
    const hwX = getSafeInnerHalfWidth(y, yBottom, sy, sx, clearance)
    const hwZ = getSafeInnerHalfWidth(y, yBottom, sy, sz, clearance)
    if (hwX < 0 || hwZ < 0) {
      continue
    }

    const nx = Math.floor((2 * hwX) / pitch) + 1
    const nz = Math.floor((2 * hwZ) / pitch) + 1
    const startX = -((nx - 1) * pitch) / 2
    const startZ = -((nz - 1) * pitch) / 2

    const layerPts: Array<{ dx: number; dz: number; r2: number }> = []
    for (let ix = 0; ix < nx; ix++) {
      const dx = startX + ix * pitch
      for (let iz = 0; iz < nz; iz++) {
        const dz = startZ + iz * pitch
        layerPts.push({ dx, dz, r2: dx * dx + dz * dz })
      }
    }

    // Fill from the horizontal center outward so partial top layers stay centered.
    layerPts.sort((a, b) => a.r2 - b.r2 || a.dx - b.dx || a.dz - b.dz)
    for (const pt of layerPts) {
      slots.push([cx + pt.dx, y, cz + pt.dz])
    }
  }

  return slots
}

export function computeHopperBallLayout(
  bounds: HopperBounds,
  ballCount: number,
  options?: {
    baseRadius?: number
    preferredScale?: number
    minScale?: number
    safetyMargin?: number
  }
): { scale: number; positions: Array<[number, number, number]> } {
  const baseRadius = options?.baseRadius ?? HOPPER_BALL_BASE_RADIUS
  const preferredScale = options?.preferredScale ?? DEFAULT_HOPPER_BALL_SCALE
  const minScale = options?.minScale ?? 0.45
  const safetyMargin = options?.safetyMargin ?? 0.25

  const targetCount = Math.max(0, Math.round(ballCount))
  if (targetCount === 0) {
    return { scale: preferredScale, positions: [] }
  }

  let scale = preferredScale
  let bestSlots = buildSlotsForScale(bounds, scale, baseRadius, safetyMargin)
  let bestScale = scale

  while (bestSlots.length < targetCount && scale - 0.05 >= minScale - 1e-6) {
    scale = Number((scale - 0.05).toFixed(3))
    const candidate = buildSlotsForScale(bounds, scale, baseRadius, safetyMargin)
    if (candidate.length >= bestSlots.length) {
      bestSlots = candidate
      bestScale = scale
    }
  }

  // Cap visible rendered balls to available interior slots without mutating inventory count.
  const visibleCount = Math.min(targetCount, bestSlots.length)
  return {
    scale: bestScale,
    positions: bestSlots.slice(0, visibleCount),
  }
}
