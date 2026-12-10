import fs from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'
import {
  DEFAULT_HOPPER_BALL_SCALE,
  HOPPER_BALL_BASE_RADIUS,
  HopperBounds,
  INITIAL_HOPPER_CAPACITY,
  computeHopperBallLayout,
  getDefaultHopperBounds,
  matchHopperSlotFromBounds,
} from './hopperBallLayout'

function pointTriangleDistSq(
  px: number,
  py: number,
  pz: number,
  ax: number,
  ay: number,
  az: number,
  bx: number,
  by: number,
  bz: number,
  cx: number,
  cy: number,
  cz: number
): number {
  const abx = bx - ax
  const aby = by - ay
  const abz = bz - az
  const acx = cx - ax
  const acy = cy - ay
  const acz = cz - az
  const apx = px - ax
  const apy = py - ay
  const apz = pz - az

  const d1 = abx * apx + aby * apy + abz * apz
  const d2 = acx * apx + acy * apy + acz * apz
  if (d1 <= 0 && d2 <= 0) return apx * apx + apy * apy + apz * apz

  const bpx = px - bx
  const bpy = py - by
  const bpz = pz - bz
  const d3 = abx * bpx + aby * bpy + abz * bpz
  const d4 = acx * bpx + acy * bpy + acz * bpz
  if (d3 >= 0 && d4 <= d3) return bpx * bpx + bpy * bpy + bpz * bpz

  const vc = d1 * d4 - d3 * d2
  if (vc <= 0 && d1 >= 0 && d3 <= 0) {
    const v = d1 / (d1 - d3)
    const dx = apx - v * abx
    const dy = apy - v * aby
    const dz = apz - v * abz
    return dx * dx + dy * dy + dz * dz
  }

  const cpx = px - cx
  const cpy = py - cy
  const cpz = pz - cz
  const d5 = abx * cpx + aby * cpy + abz * cpz
  const d6 = acx * cpx + acy * cpy + acz * cpz
  if (d6 >= 0 && d5 <= d6) return cpx * cpx + cpy * cpy + cpz * cpz

  const vb = d5 * d2 - d1 * d6
  if (vb <= 0 && d2 >= 0 && d6 <= 0) {
    const w = d2 / (d2 - d6)
    const dx = apx - w * acx
    const dy = apy - w * acy
    const dz = apz - w * acz
    return dx * dx + dy * dy + dz * dz
  }

  const va = d3 * d6 - d5 * d4
  if (va <= 0 && d4 - d3 >= 0 && d5 - d6 >= 0) {
    const w = (d4 - d3) / (d4 - d3 + (d5 - d6))
    const dx = bpx - w * (cx - bx)
    const dy = bpy - w * (cy - by)
    const dz = bpz - w * (cz - bz)
    return dx * dx + dy * dy + dz * dz
  }

  const denom = 1 / (va + vb + vc)
  const v = vb * denom
  const w = vc * denom
  const dx = apx - abx * v - acx * w
  const dy = apy - aby * v - acy * w
  const dz = apz - abz * v - acz * w
  return dx * dx + dy * dy + dz * dz
}

describe('hopperBallLayout', () => {
  it('keeps all 294 initial balls strictly inside every CAD hopper mesh cavity', () => {
    const geomPath = path.resolve(__dirname, '../../../../../cad/scenes/factory-real-geometry.json')
    const geomData = JSON.parse(fs.readFileSync(geomPath, 'utf8'))
    const storageMeshes = geomData.meshes.filter((m: any) => String(m.name || '').includes('Storage'))
    expect(storageMeshes.length).toBeGreaterThanOrEqual(12)

    const seenSlots = new Set<string>()
    for (const mesh of storageMeshes) {
      const pos: number[] = mesh.positions
      const indices: number[] = mesh.indices
      let minX = Infinity
      let maxX = -Infinity
      let minY = Infinity
      let maxY = -Infinity
      let minZ = Infinity
      let maxZ = -Infinity
      for (let i = 0; i < pos.length; i += 3) {
        minX = Math.min(minX, pos[i])
        maxX = Math.max(maxX, pos[i])
        minY = Math.min(minY, pos[i + 1])
        maxY = Math.max(maxY, pos[i + 1])
        minZ = Math.min(minZ, pos[i + 2])
        maxZ = Math.max(maxZ, pos[i + 2])
      }
      const bounds: HopperBounds = { minX, maxX, minY, maxY, minZ, maxZ }
      const slot = matchHopperSlotFromBounds(bounds)
      expect(slot).not.toBeNull()
      const slotKey = `${slot!.line}-${slot!.pos}`
      if (seenSlots.has(slotKey)) continue
      seenSlots.add(slotKey)

      const { scale, positions } = computeHopperBallLayout(bounds, INITIAL_HOPPER_CAPACITY)
      expect(scale).toBe(DEFAULT_HOPPER_BALL_SCALE)
      expect(positions.length).toBe(INITIAL_HOPPER_CAPACITY)

      const r = HOPPER_BALL_BASE_RADIUS * scale
      for (let i = 0; i < positions.length; i++) {
        const [bx, by, bz] = positions[i]
        // Vertical clearance from bottom gate (minY) and top rim (maxY)
        expect(by).toBeGreaterThanOrEqual(bounds.minY + r)
        expect(by).toBeLessThanOrEqual(bounds.maxY - r)

        // Exact 3D Euclidean distance from ball center to every CAD hopper triangle >= r
        let minDistSq = Infinity
        for (let t = 0; t < indices.length; t += 3) {
          const i0 = indices[t] * 3
          const i1 = indices[t + 1] * 3
          const i2 = indices[t + 2] * 3
          const dSq = pointTriangleDistSq(
            bx,
            by,
            bz,
            pos[i0],
            pos[i0 + 1],
            pos[i0 + 2],
            pos[i1],
            pos[i1 + 1],
            pos[i1 + 2],
            pos[i2],
            pos[i2 + 1],
            pos[i2 + 2]
          )
          if (dSq < minDistSq) minDistSq = dSq
        }
        expect(Math.sqrt(minDistSq)).toBeGreaterThan(r + 0.1)
      }
    }

    expect(seenSlots.size).toBe(12)
  })

  it('reduces scale or caps visible balls if inventory exceeds cavity capacity without overflowing', () => {
    const bounds = getDefaultHopperBounds(1, 1)
    const { scale, positions } = computeHopperBallLayout(bounds, 5000)
    const r = HOPPER_BALL_BASE_RADIUS * scale
    expect(scale).toBeLessThan(DEFAULT_HOPPER_BALL_SCALE)
    expect(positions.length).toBeLessThan(5000)
    for (const [bx, by, bz] of positions) {
      expect(by).toBeGreaterThanOrEqual(bounds.minY + r)
      expect(by).toBeLessThanOrEqual(bounds.maxY - r)
      expect(Math.abs(bx - (-60))).toBeLessThanOrEqual(14.0 - r)
      expect(Math.abs(bz - 10)).toBeLessThanOrEqual(14.0 - r)
    }
  })
})
