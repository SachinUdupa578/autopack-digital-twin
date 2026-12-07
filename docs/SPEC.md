# AutoPack Digital Twin — Full Project Specification

> **Document status:** AUTHORITATIVE  
> **Version:** 1.0.0  
> **Date:** 2026-11-27  
> **Source:** User specification verbatim, sections 0–35

---

## Section 0 — Project Overview

**Project name:** AutoPack Digital Twin-Based Production Scheduling System  
**Short name:** AutoPack  
**Repository:** `scheduling-digital-twin`

AutoPack is a real-time digital twin of a multi-line automated packaging factory. The system ingests live sensor data, maintains a synchronised virtual replica of the physical plant, runs scheduling optimisation, and exposes a 3-D visualisation dashboard. The goal is to demonstrate that digital-twin-driven scheduling reduces changeover time and improves throughput vs. a fixed schedule.

---

## Section 1 — Physical Plant Description

### 1.1 Factory layout

The factory contains **3 production lines** (Line 1, Line 2, Line 3) arranged parallel to each other along the X-axis of the building. Each line is separated by approximately 57 mm (CAD units; real-world scale TBD). A **shared return/collection conveyor** (the "main belt") runs perpendicular to the production lines, collecting finished packages from all three lines.

### 1.2 Production lines

Each production line consists of:
- 1 **main conveyor belt** (Conveyer Belt in CAD) running along the X-axis
- 2 **rollers** (left-end + right-end) with associated roller shafts and roller housings
- 4 **dispensers** (one per product) at fixed X positions: −60, −20, +20, +60 mm
- 4 **dispenser housings** (one per dispenser)
- 4 **chutes** (one per dispenser, below the dispenser)
- 4 **dispenser shafts** (actuation shaft per dispenser)
- 4 **hoppers / storage bins** (one per product) above each dispenser

### 1.3 Shared infrastructure

- **Return belt (main collection conveyor):** perpendicular belt at y ≈ −39, running from x ≈ 0 to x ≈ 150, shared across all 3 lines. Collects packaged output.
- 3 sets of roller housings and roller shafts for the return belt.

### 1.4 Products

4 products labelled **P1, P2, P3, P4**. Each product has a dedicated hopper and dispenser on each of the 3 production lines, giving 12 hoppers total.

| Hopper Position (X) | Product |
|---|---|
| −60 mm | P1 |
| −20 mm | P2 |
| +20 mm | P3 |
| +60 mm | P4 |

> **ASSUMED** mapping (not in CAD metadata). Flagged for user confirmation.

---

## Section 2 — System Objectives

1. Build a live **Digital Twin** that mirrors physical state at ≤ 100 ms latency.
2. Run **production scheduling** optimisation (rule-based initially, ML-augmented later).
3. Provide a **3-D visualisation** of the factory with live KPI overlays.
4. Enable **what-if simulation** without affecting the physical plant.
5. Store historical sensor data in a **time-series database** for analytics.
6. Expose a **REST + WebSocket API** for external system integration.

---

## Section 3 — CAD Integration Requirements

### 3.1 Source file

- File: `cad/factory_assembly.glb` (GLB binary, Three.js compatible)
- Inventory: `cad/assembly-mesh-inventory.csv`
- Mesh count: 168 occurrences, 9 component types

### 3.2 CAD component types (from assembly-mesh-inventory.csv)

| Component Name | Proposed Role |
|---|---|
| Conveyer Belt | conveyor |
| Roller for Belt | roller |
| Roller Shaft for Belt | structure |
| Roller Housing for Belt | structure |
| Dispenser | dispenser |
| Dispenser Shaft | structure |
| Dispenser Housing | structure |
| Chute | chute |
| Storage | hopper |

### 3.3 CAD mapping file

A `cad/cad_mapping.json` file shall be maintained. Each entry contains:
- `cad_mesh_index` — integer mesh index (reference into CSV)
- `component_id` — stable slug, e.g. `line1_hopper_P1`
- `original_name` — string as in CSV
- `hierarchy_path` — slash-separated path
- `transform` — `{x, y, z}` center in millimetres
- `units` — `"millimeter"`
- `dimensions` — `{size_x, size_y, size_z}` in mm
- `proposed_role` — one of: `hopper`, `dispenser`, `conveyor`, `roller`, `structure`, `chute`
- `classification_confidence` — `"HIGH"`, `"MEDIUM"`, or `"LOW"`
- `proposed_line` — `1`, `2`, `3`, or `"shared"`
- `hopper_position` — integer 1–4 within line, or `null`
- `proposed_product` — `"P1"`–`"P4"`, or `null`
- `provenance` — `"CAD"`
- `approval_state` — `"PENDING"` until human-approved, then `"APPROVED"`

### 3.4 Coordinate system

| Axis | Direction |
|---|---|
| X | Along production line (conveyor travel direction) |
| Y | Vertical (up = +Y in CAD view) |
| Z | Cross-line separation (each line offset by ~57 mm) |

**Line Z-centres (from CAD):**
- Line 1: z = 10 mm
- Line 2: z = −47 mm
- Line 3: z = −104 mm
- Return belt: y ≈ −39 mm (perpendicular, shared)

---

## Section 4 — Software Architecture

### 4.1 Layers

```
┌─────────────────────────────────────────────────────┐
│          Visualisation Layer  (Three.js / React)    │
├─────────────────────────────────────────────────────┤
│            API Layer  (FastAPI / WebSocket)          │
├─────────────────────────────────────────────────────┤
│    Digital Twin Engine  (Python, asyncio)            │
│    ├── State Synchroniser                            │
│    ├── Scheduler / Optimiser                         │
│    └── Simulation Engine                             │
├─────────────────────────────────────────────────────┤
│    Data Layer                                        │
│    ├── Time-series DB  (InfluxDB / TimescaleDB)      │
│    ├── State Store  (Redis)                          │
│    └── Config Store  (PostgreSQL / SQLite)           │
├─────────────────────────────────────────────────────┤
│    Sensor / PLC Interface Layer  (MQTT / OPC-UA)     │
└─────────────────────────────────────────────────────┘
```

### 4.2 Technology stack (selected / assumed)

| Component | Technology | Status |
|---|---|---|
| Backend | Python 3.11+, FastAPI, asyncio | DECIDED |
| Frontend | React 18, Three.js / React-Three-Fiber | DECIDED |
| CAD loader | Three.js GLTFLoader | DECIDED |
| Message broker | MQTT (Mosquitto) | ASSUMED |
| Time-series DB | InfluxDB 2.x | ASSUMED |
| State cache | Redis 7 | ASSUMED |
| Config DB | SQLite (dev), PostgreSQL (prod) | ASSUMED |
| Scheduler | Python (custom rule-based v1) | DECIDED |
| Containerisation | Docker Compose | ASSUMED |

---

## Section 5 — Data Model

### 5.1 Plant state document (in-memory / Redis)

```json
{
  "timestamp": "ISO-8601",
  "lines": {
    "line1": {
      "conveyor_running": true,
      "conveyor_speed_mps": 0.5,
      "hoppers": {
        "P1": {"fill_level_pct": 85.2, "fill_kg": 42.6},
        "P2": {"fill_level_pct": 60.1, "fill_kg": 30.1},
        "P3": {"fill_level_pct": 40.0, "fill_kg": 20.0},
        "P4": {"fill_level_pct": 92.0, "fill_kg": 46.0}
      },
      "dispensers": {
        "P1": {"active": true, "rate_units_per_min": 120},
        "P2": {"active": false, "rate_units_per_min": 0},
        "P3": {"active": false, "rate_units_per_min": 0},
        "P4": {"active": true, "rate_units_per_min": 110}
      },
      "current_product": "P1",
      "schedule_slot": 3
    }
  },
  "return_belt_running": true,
  "alarms": []
}
```

### 5.2 Sensor data schema (InfluxDB)

| Measurement | Tags | Fields |
|---|---|---|
| `hopper_level` | line, product | fill_pct, fill_kg |
| `conveyor_state` | line | running (bool), speed_mps |
| `dispenser_state` | line, product | active (bool), rate |
| `alarm_event` | line, product, type | severity, message |

---

## Section 6 — Scheduling Algorithm

### 6.1 Version 1 — Rule-based scheduler

Inputs:
- Current hopper fill levels (from sensor / simulated)
- Production targets (units per shift per product)
- Changeover time matrix (product × product × line)
- Current line states

Rules (priority order):
1. If hopper fill < LOW_THRESHOLD → raise alarm, do not schedule that product
2. If remaining target for a product > 0 and line is idle → schedule that product
3. Minimise total weighted changeover time
4. Balance load across lines

Output: Schedule table `{line: {slot_start, slot_end, product, quantity}}`

### 6.2 Version 2 (future) — ML-augmented scheduler

- Demand forecasting via time-series model (LSTM / Prophet)
- Reinforcement-learning-based slot optimisation
- Out-of-scope for initial release

---

## Section 7 — API Specification

### 7.1 REST endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/api/v1/state` | Full plant state snapshot |
| GET | `/api/v1/lines/{line_id}` | Single line state |
| GET | `/api/v1/hoppers` | All hopper levels |
| GET | `/api/v1/schedule` | Current schedule |
| POST | `/api/v1/schedule` | Submit new schedule |
| GET | `/api/v1/history?from=&to=` | Historical data |
| GET | `/api/v1/cad/mapping` | CAD component mapping |
| PUT | `/api/v1/cad/mapping/{id}` | Update a mapping entry |
| GET | `/api/v1/health` | Health check |

### 7.2 WebSocket

- Endpoint: `ws://host/ws/state`
- Push rate: configurable, default 100 ms
- Message format: JSON plant state document (§5.1)

---

## Section 8 — Visualisation Requirements

### 8.1 3-D scene

- Load `factory_assembly.glb` via Three.js GLTFLoader
- Apply `cad_mapping.json` to identify and label components
- Colour-code by state:
  - Hopper: green (>50%), amber (20–50%), red (<20%)
  - Conveyor belt: animated texture when running
  - Dispenser: pulsing highlight when active
  - Alarm: red outline + tooltip

### 8.2 HUD overlays

- Per-line KPI panel: throughput (units/hr), OEE, current product
- Global KPI: total output, schedule adherence, alarms
- Time controls: live / playback mode

### 8.3 Camera presets

- Overview (isometric)
- Line 1 / Line 2 / Line 3 close-up
- Return belt view
- Free-fly mode

---

## Section 9 — Simulation Mode

When no live sensor data is available, the system operates in **simulation mode**:

- Hoppers drain at configurable rates per product
- Conveyor speed is fixed (default 0.5 m/s simulated)
- Dispenser activation follows the current schedule
- Noise is injected (configurable σ) to simulate sensor jitter
- Simulation time can be accelerated (up to 100× real time)

---

## Section 10 — Sensor Interface

### 10.1 Data sources (assumed, to be confirmed with client)

| Sensor | Protocol | Topic/Register |
|---|---|---|
| Hopper level | MQTT | `autopack/{line}/{product}/level` |
| Conveyor speed | MQTT | `autopack/{line}/conveyor/speed` |
| Dispenser active | MQTT | `autopack/{line}/{product}/dispenser` |
| PLC heartbeat | MQTT | `autopack/plc/heartbeat` |

### 10.2 Data quality

- Missing readings: last-known-good retained for ≤ 5 s, then alarm raised
- Out-of-range: flag and discard, retain last-known-good
- Duplicate: deduplicated by timestamp within 50 ms window

---

## Section 11 — Configuration Management

### 11.1 Configuration file hierarchy

```
config/
  default.yaml        # Shipped defaults (never edited by user)
  local.yaml          # Machine-specific overrides (gitignored)
  lines.yaml          # Line definitions (names, speeds, products)
  products.yaml       # Product definitions (names, densities, targets)
  schedule.yaml       # Active schedule
  thresholds.yaml     # Alarm thresholds
```

### 11.2 Key configurable values

| Parameter | Default | Unit |
|---|---|---|
| Conveyor speed | 0.5 | m/s |
| Hopper low threshold | 20 | % |
| Hopper critical threshold | 10 | % |
| Sensor timeout | 5 | s |
| Twin refresh rate | 100 | ms |
| Simulation time-scale | 1.0 | × |
| Products per line | 4 | — |

---

## Section 12 — Persistence & Data Retention

| Data type | Store | Retention |
|---|---|---|
| Live state | Redis | Last 24 h ring buffer |
| Time-series metrics | InfluxDB | 90 days (configurable) |
| Schedule history | PostgreSQL/SQLite | Unlimited |
| Alarms & events | PostgreSQL/SQLite | 1 year |
| CAD mapping | JSON file + DB | Unlimited |

---

## Section 13 — Security Requirements

- All REST endpoints protected by API key (Bearer token) in production
- WebSocket authenticated on upgrade handshake
- TLS required in production deployment
- CAD mapping `PUT` endpoint requires elevated role (`admin`)
- Credentials stored in environment variables, never in source
- `.gitignore` must exclude all secret files

---

## Section 14 — Performance Requirements

| Metric | Target |
|---|---|
| Digital twin latency (sensor → state) | ≤ 100 ms |
| API response time (p95) | ≤ 50 ms |
| WebSocket push rate | 10 Hz (configurable) |
| 3-D render frame rate | ≥ 30 fps on mid-range GPU |
| Simulation speed | Up to 100× real time |
| Concurrent WebSocket clients | ≥ 50 |

---

## Section 15 — Reliability Requirements

| Requirement | Target |
|---|---|
| System availability | 99.5% during shift hours |
| Data loss on restart | Zero (Redis AOF + DB) |
| Sensor fault tolerance | Last-known-good ≤ 5 s |
| Graceful degradation | Simulation fallback if sensors lost |

---

## Section 16 — Scalability

- Horizontal scaling of API layer via load balancer (future)
- InfluxDB clustering (future)
- Current target: single-node deployment

---

## Section 17 — Development Environment

### 17.1 Prerequisites

- Python 3.11+
- Node.js 20 LTS
- Docker & Docker Compose
- Git

### 17.2 Setup

```bash
# Backend
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# Frontend
npm install
npm run dev
```

### 17.3 Repository structure (target)

```
scheduling-digital-twin/
├── cad/                    # CAD assets
│   ├── factory_assembly.glb
│   ├── assembly-mesh-inventory.csv
│   └── cad_mapping.json
├── config/                 # YAML configuration
├── docs/                   # Documentation
│   ├── SPEC.md             # This file
│   ├── PROGRESS.md
│   ├── DECISIONS.md
│   ├── ASSUMPTIONS.md
│   ├── COMMISSIONING.md
│   └── ACCEPTANCE_CHECKLIST.md
├── src/
│   ├── twin/               # Digital twin engine (Python)
│   ├── api/                # FastAPI application
│   ├── scheduler/          # Scheduling module
│   ├── sensor/             # Sensor interface
│   └── frontend/           # React + Three.js frontend
├── tests/
├── docker/
├── .env.example
├── .gitignore
├── README.md
├── ARCHITECTURE.md
└── requirements.txt
```

---

## Section 18 — Testing Requirements

| Test type | Coverage target | Tooling |
|---|---|---|
| Unit tests | ≥ 80% (backend) | pytest |
| Integration tests | Key API endpoints | pytest + httpx |
| Frontend unit tests | ≥ 60% | Vitest |
| E2E tests | Critical user journeys | Playwright |
| Performance tests | API + WebSocket | Locust |

---

## Section 19 — CI/CD Pipeline

- GitHub Actions (or equivalent)
- On pull request: lint, type-check, unit tests
- On merge to `main`: full test suite + Docker build
- Deployment: manual trigger (or auto to staging)

---

## Section 20 — Logging & Observability

| Component | Logging | Metrics | Tracing |
|---|---|---|---|
| Twin engine | structlog JSON | Prometheus | OpenTelemetry |
| API | structlog JSON | Prometheus | OpenTelemetry |
| Frontend | console (dev), Sentry (prod) | — | — |
| Scheduler | structlog JSON | Prometheus | — |

---

## Section 21 — Error Handling

- All unhandled exceptions logged with full traceback
- API returns RFC 7807 Problem Details JSON on error
- WebSocket reconnects automatically with exponential back-off (max 30 s)
- Twin engine: supervisor restarts crashed sub-tasks

---

## Section 22 — CAD Pipeline

### 22.1 Workflow

1. Export Fusion 360 / SolidWorks assembly as GLB
2. Run `inspect-cad.mjs` → generates `assembly-mesh-inventory.csv`
3. Human reviews CSV → edits `cad_mapping.json` approval states
4. Frontend loads GLB + mapping at startup
5. Backend serves `/api/v1/cad/mapping`

### 22.2 Versioning

- CAD file versioned by SHA-256 hash stored in `cad_mapping.json` header
- Breaking CAD change → increment mapping schema version → alert admin

---

## Section 23 — Hopper Fill Model

### 23.1 Physical parameters (ASSUMED)

| Parameter | Value | Provenance |
|---|---|---|
| Hopper capacity | 50 kg | ASSUMED |
| Max fill rate (refill) | 100 kg/min | ASSUMED |
| Dispense rate (per line) | 2 kg/min | ASSUMED |
| Low-level alarm | 20% (10 kg) | ASSUMED |
| Critical alarm | 10% (5 kg) | ASSUMED |

### 23.2 Level sensor model

- Output: 0–100% (continuous)
- Update frequency: 1 Hz
- Noise model: Gaussian, σ = 0.5% (ASSUMED)

---

## Section 24 — Conveyor Model

### 24.1 Physical parameters (ASSUMED)

| Parameter | Value | Provenance |
|---|---|---|
| Belt length | 162 mm (CAD) | CAD |
| Belt width | 12 mm (CAD) | CAD |
| Nominal speed | 0.5 m/s | ASSUMED |
| Acceleration | 0.1 m/s² | ASSUMED |
| Start-up time | 5 s | ASSUMED |

---

## Section 25 — Dispenser Model

### 25.1 Physical parameters (ASSUMED)

| Parameter | Value | Provenance |
|---|---|---|
| Dispenser aperture | 14 × 6 mm (CAD) | CAD |
| Max rate | 150 units/min | ASSUMED |
| Min rate | 10 units/min | ASSUMED |
| Changeover time | 30 s (between products on same line) | ASSUMED |

---

## Section 26 — Schedule Data Model

```json
{
  "schedule_id": "uuid",
  "created_at": "ISO-8601",
  "valid_from": "ISO-8601",
  "valid_to": "ISO-8601",
  "slots": [
    {
      "slot_id": "uuid",
      "line": "line1",
      "product": "P1",
      "start_time": "ISO-8601",
      "end_time": "ISO-8601",
      "target_quantity": 1200,
      "actual_quantity": null,
      "state": "PLANNED"
    }
  ]
}
```

Slot states: `PLANNED → ACTIVE → COMPLETE | ABORTED`

---

## Section 27 — Alarm Model

| Alarm type | Trigger | Severity |
|---|---|---|
| `HOPPER_LOW` | fill < 20% | WARNING |
| `HOPPER_CRITICAL` | fill < 10% | CRITICAL |
| `CONVEYOR_FAULT` | belt stopped unexpectedly | CRITICAL |
| `DISPENSER_FAULT` | dispenser not responding | ERROR |
| `SENSOR_TIMEOUT` | no reading > 5 s | WARNING |
| `SCHEDULE_OVERRUN` | slot overran by > 10% | WARNING |

---

## Section 28 — User Interface Requirements

### 28.1 Pages / views

| View | Description |
|---|---|
| Dashboard | KPIs, 3-D plant view, active alarms |
| Schedule | Gantt chart of current + upcoming slots |
| History | Charts of past production |
| Alarms | Alarm log with ack/clear |
| Configuration | Edit thresholds, products, speeds |
| CAD Mapping | Review and approve component mappings |

### 28.2 Responsive design

- Target: 1920×1080 desktop primary
- Tablet (1024×768): supported
- Mobile: not required for v1

---

## Section 29 — Internationalisation

- v1: English only
- v2: i18n framework in place (react-i18next), translations TBD

---

## Section 30 — Accessibility

- WCAG 2.1 Level AA for non-3D UI elements
- 3-D scene: not in scope for accessibility (noted as limitation)
- Keyboard navigation for all dashboard controls

---

## Section 31 — Documentation Requirements

| Document | Location | Audience |
|---|---|---|
| This spec | `docs/SPEC.md` | Dev team |
| Progress tracker | `docs/PROGRESS.md` | Dev team |
| Engineering decisions | `docs/DECISIONS.md` | Dev team |
| Assumptions log | `docs/ASSUMPTIONS.md` | Dev + Client |
| Commissioning guide | `docs/COMMISSIONING.md` | Ops team |
| Acceptance checklist | `docs/ACCEPTANCE_CHECKLIST.md` | Dev + Client |
| README | `README.md` | All |
| Architecture | `ARCHITECTURE.md` | Dev team |
| API reference | auto-generated from FastAPI | Dev + integrators |

---

## Section 32 — Delivery Milestones

| Milestone | Description | Target |
|---|---|---|
| M0 | Repo bootstrapped, CAD ingested, docs skeleton | Week 1 |
| M1 | Digital twin engine running in simulation mode | Week 3 |
| M2 | REST + WebSocket API live | Week 4 |
| M3 | 3-D visualisation showing live state | Week 6 |
| M4 | Rule-based scheduler integrated | Week 8 |
| M5 | Sensor interface (MQTT) live | Week 10 |
| M6 | Full acceptance testing | Week 12 |
| M7 | Production deployment | Week 14 |

---

## Section 33 — Risks & Mitigations

| Risk | Probability | Impact | Mitigation |
|---|---|---|---|
| CAD scale unknown | HIGH | MEDIUM | Confirm units with client before M1 |
| Sensor protocol not confirmed | HIGH | HIGH | Use MQTT adapter pattern; swap later |
| Hopper capacity assumptions wrong | MEDIUM | MEDIUM | Parameterise all physical constants |
| Three.js performance with 168 meshes | LOW | MEDIUM | LOD + instancing if needed |
| PLC integration complexity | MEDIUM | HIGH | Decouple via MQTT; stub for dev |

---

## Section 34 — Glossary

| Term | Definition |
|---|---|
| Digital Twin | Virtual real-time replica of a physical system |
| Hopper | Storage bin above a dispenser, holds one product type |
| Dispenser | Mechanism that meters product from hopper onto belt |
| Chute | Inclined guide that directs product from dispenser to belt |
| GLB | GL Transmission Format Binary — 3-D asset format |
| OEE | Overall Equipment Effectiveness |
| PLC | Programmable Logic Controller |
| MQTT | Message Queuing Telemetry Transport |
| CAD | Computer-Aided Design |
| KPI | Key Performance Indicator |

---

## Section 35 — Open Questions (requires client confirmation)

| # | Question | Impact | Raised |
|---|---|---|---|
| OQ-01 | What are the real-world units (mm → m scale factor)? | Physical model accuracy | 2026-11-27 |
| OQ-02 | Is product-to-position mapping (P1=x−60 etc.) correct? | Scheduling correctness | 2026-11-27 |
| OQ-03 | Confirm sensor protocol (MQTT assumed) | M5 delivery | 2026-11-27 |
| OQ-04 | Confirm hopper capacity (50 kg assumed) | Alarm thresholds | 2026-11-27 |
| OQ-05 | Confirm dispense rate (2 kg/min assumed) | Schedule accuracy | 2026-11-27 |
| OQ-06 | Are 9 extra Storage mesh instances in CAD truly duplicates? | CAD mapping | 2026-11-27 |
| OQ-07 | What PLC/SCADA system does the plant use? | Sensor interface | 2026-11-27 |
| OQ-08 | Is the return/collection belt "Line 4" or labelled differently? | UI / schedule | 2026-11-27 |
| OQ-09 | Changeover time matrix — values required | Scheduler accuracy | 2026-11-27 |
| OQ-10 | Target throughput per product per shift | Schedule targets | 2026-11-27 |

---

*End of specification. All sections marked ASSUMED require client confirmation before acceptance.*
