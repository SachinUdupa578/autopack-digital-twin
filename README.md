# AutoPack Digital Twin — Closed-Loop Multi-Agent Production Scheduling Platform

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](#technology-stack)
[![FastAPI](https://img.shields.io/badge/FastAPI-Real--Time%20WS%20%26%20REST-009688?logo=fastapi&logoColor=white)](#technology-stack)
[![React](https://img.shields.io/badge/React%20%2B%20TypeScript-Operations%20Portal-61DAFB?logo=react&logoColor=black)](#technology-stack)
[![Three.js](https://img.shields.io/badge/3D%20Visualization-Dual%20Factory%20Viewports-000000?logo=threedotjs&logoColor=white)](#operations-portal--dual-3d-visualization)
[![Reinforcement Learning](https://img.shields.io/badge/AI%20Scheduling-PPO%20RL%20%2B%20Rule--Based%20%2B%20Main%20Agent-F97316)](#multi-agent-scheduling--safety-evaluation)

**AutoPack Digital Twin** is a full-stack, closed-loop cyber-physical production scheduling system for a multi-line automated packaging and dispensing factory.

Instead of sending unverified AI schedules directly to physical machinery, every incoming order batch is first **simulated and stress-tested across competing AI schedulers inside an isolated Digital Twin**, evaluated for safety and efficiency by a **Main Agent Coordinator**, and only then released to the **Physical Production Model**—with strict non-simultaneous execution separation, physics-driven equipment telemetry, automated protection stops, and 34+ interactive what-if fault and demand scenarios.

---

## Why This Project Exists

Traditional factory schedulers suffer from two major flaws:
1. **Static rule engines** struggle to adapt dynamically to uneven hopper stock, thermal buildup, degraded equipment, and multi-line fault disruptions.
2. **Unconstrained AI/RL schedulers** cannot be trusted directly on live industrial equipment because a single bad routing decision can overload a hot motor, route orders into a jammed conveyor, or deadlock branch junctions.

**AutoPack Digital Twin solves both** by enforcing a **Digital Twin Execution Gate** between decision-making and physical execution. Every candidate plan proves itself in virtual physics before a single physical box moves.

---

## Closed-Loop 3-Stage Sequential Execution Gate

Every order batch (and every live demand-spike scenario) passes through a strict **3-stage sequential pipeline** enforced by `TwinExecutionGate` (`backend/src/system/twin_gate.py`) and `BatchPlanningCoordinator` (`backend/src/agents/coordinator.py`). The **Digital Twin Model** and **Production Model** **never execute the same plan simultaneously**.

```mermaid
flowchart LR
    A[Incoming Order Batch / Demand Burst] --> B

    subgraph S1[Stage 1: Digital Twin Simulation - ACTIVE: DIGITAL TWIN]
        B[Clone Exact Factory Snapshot] --> C[Trial 1/2: Rule-Based Plan]
        C --> D[Reset Twin to Identical Batch Start]
        D --> E[Trial 2/2: PPO RL Agent Plan]
    end

    subgraph S2[Stage 2: Main Agent Evaluation - BOTH MODELS PAUSED]
        E --> F[Compare Safety, Makespan, Throughput & Health]
        F --> G[Select Winning Safe Plan]
    end

    subgraph S3[Stage 3: Production Execution - ACTIVE: PRODUCTION]
        G --> H[Dispatch Winner to Physical Factory Floor]
        H --> I[Parallel Multi-Line Execution]
    end

    S1 -. Production Model Holds Idle .-> S2
    S3 -. Digital Twin Locked on Standby .-> S3
```

| Stage | Pipeline State | Active 3D Model | What Happens |
| :--- | :--- | :--- | :--- |
| **Stage 1 — Trial 1/2** | `TWIN_SIMULATING` | **Digital Twin (Left)** | Runs the **Rule-Based** plan inside an isolated `clone_isolated_sandbox()` snapshot (~4.0s visual playback). Production stays on `HOLDING — AWAITING TWIN & AGENT APPROVAL`. |
| **Stage 1 — Trial 2/2** | `TWIN_SIMULATING` | **Digital Twin (Left)** | Resets the Digital Twin back to the exact initial batch-start state and runs the **PPO RL Agent** plan (~4.0s playback) for direct apples-to-apples comparison. Production remains held. |
| **Stage 2 — Evaluation** | `AGENT_EVALUATING` | **None (Paused)** | Both models hold stationary (~2.75s) while the **Main Agent** displays side-by-side KPIs, safety classifications, projected makespan, and tags the `WINNER`. |
| **Stage 3 — Execution** | `PRODUCTION_EXECUTING` | **Production (Right)** | Dispatches **only the winning safe plan** to the physical `ProductionOrchestrator` for real-time parallel execution across healthy lines. Digital Twin remains strictly idle (`VERIFIED — STANDBY`, `0.0` speed, `0` active balls). |

---

## Factory Topology (19 Monitored Industrial Assets)

The simulated packaging plant models a complete 3-line dispensing and box-routing floor with strict inventory conservation (3,528 tracked material units) and conflict-zone routing:

* **3 Parallel Production Lines (`Line 1`, `Line 2`, `Line 3`)**:
  * **Feed Units (`L1_FEED_UNIT` – `L3_FEED_UNIT`)**: Material chutes and hoppers dispensing SKUs into boxes with real-time `hopper_level` / `hopper_fill_pct` depletion tracking.
  * **Product Conveyors (`L1_PRODUCT_CONVEYOR` – `L3_PRODUCT_CONVEYOR`)**: Line-level transport belts monitored for temperature, vibration, current draw, speed, and wear.
  * **Transfer Branches (`L1_TRANSFER_BRANCH` – `L3_TRANSFER_BRANCH`)**: Diverter/fill branches connecting each line to the shared main backbone.
* **Shared Backbone (`MAIN_BOX_CONVEYOR`)**:
  * Connects all three line junctions (`jct-branch-L1`, `jct-branch-L2`, `jct-branch-L3`).
  * Uses **conflict-zone pre-reservation (`CZ_BRANCH_k`)** before stepping onto branch junctions to prevent bidirectional entry/exit box deadlocks during simultaneous multi-line runs.

---

## Core Engineering Capabilities

### 1. Multi-Agent Scheduling & Safety Evaluation
* **Rule-Based Scheduler (`backend/src/agents/rule_based/agent.py`)**: Deterministic industrial scheduler featuring idle-line preference, inter-order concurrency distribution (`order_penalty`), intra-order SKU consolidation, and real-time fault/health filtering.
* **PPO Reinforcement Learning Agent (`backend/src/agents/rl_agent/ppo_scheduler.py`)**: Proximal Policy Optimization scheduler that extracts a normalized batch state vector (`extract_batch_state_vector`), applies real-time baseline fault/availability action masks (`compute_baseline_action_mask`), and decodes actions into full factory execution plans (`decode_action_to_plan`).
* **Main Agent Coordinator & Relative Safety Validator (`backend/src/agents/main_agent/agent.py`, `backend/src/agents/coordinator.py`)**:
  * Evaluates candidate plans inside isolated sandbox clones (`evaluate_plan_in_sandbox`) before physical dispatch.
  * **Relative Fault Evaluation**: Snapshots pre-existing faulted/latched assets at rollout start so healthy bypass plans (e.g., routing across Lines 2 & 3 while Line 1 is overheated) are properly classified as **`SAFE`** without false penalties, while any plan that routes onto a faulted line, hits a jammed `MAIN_BOX_CONVEYOR`, or triggers a *new* critical fault/protected stop is classified **`UNSAFE`** and blocked via `SharedErrorLogService`.
  * Enforces consistent faulted-line masking (`is_line_unavailable_in_baseline`) across the orchestrator, scenario engine, Rule-Based Agent, and RL Agent.

### 2. Physics-Driven Telemetry, Degradation & Protection
* **Realistic Electromechanical & Thermal Dynamics (`backend/src/simulation/health/degradation.py`, `config/health_calibration.json`)**:
  * Tracks `temperature_c`, `vibration_mms`, `current_amps`, `conveyor_speed`, `dispenser_rate`, `hopper_fill_pct`, and `box_position_mm`.
  * **First-Order Inertia & Bounded Noise**: Models realistic rise/decay inertia on motor current and vibration with tightly calibrated sensor noise (`SensorChannelBuffer` in `backend/src/telemetry/ingestion.py`), eliminating artificial spikes during idle or short normal runs.
  * **Sustained-Runtime Thermal/Mechanical Strain**: Normal intermittent runs stay cleanly in the healthy band (~25 °C ambient idle baseline); thermal soak, current drag, and mechanical vibration climb gradually only under prolonged uninterrupted load (`continuous_run_s > 180s`), with smooth exponential cooldown when idle.
* **Automated Protection & Critical Scenario Latching**:
  * Triggers `ASSET_PROTECTED_STOP` alarms and protective actions (`backend/src/alarms/service.py`) when thresholds are breached, with operator restart approval (`approve_asset_restart`).
  * **Critical Scenario Persistence (`latched_critical_metrics`)**: While a critical what-if scenario is active, faulted telemetry stays continuously latched above the Critical threshold (even after protection stop) until the user explicitly ends/restores the scenario—at which point latches release and readings smoothly recover toward baseline.
  * **Startup Orphan-Fault Recovery (`recover_all_orphaned_faults`)**: Automatically clears stale persisted scenario latches on backend restart if no live scenario is running, ensuring no production line can ever remain permanently locked across restarts.
* **Fleet-Wide Health Summary**: Computes live `mean_temperature_c`, `min_temperature_c`, `max_temperature_c`, and `hottest_asset_id` across all 19 monitored assets.

### 3. Interactive What-If Scenario Engine (34+ Scenarios)
Located in `backend/src/scenarios/engine.py` (`LiveScenarioController`), enabling real-time fault injection, live recovery, and resilience testing:
* **Critical Physical Faults**: `machine_rapid_overheating`, `machine_high_vibration`, `machine_overcurrent`, `conveyor_belt_jam`, `branch_obstruction`, `material_chute_blockage`, and `MAIN_BOX_CONVEYOR` hard jams.
* **Degradation & Stock Stress**: Slow-feed degradation, thermal cooling degradation, imbalance, and uneven hopper depletion.
* **Demand Bursts**: Multi-order demand spikes routed directly into the sequential Digital Twin gate (`defer_demand_to_coordinator=True`) so the entire burst is evaluated and distributed across all available healthy lines.

### 4. Operations Portal & Dual 3D Visualization
Built in `apps/operations/` with an enterprise **monochrome dark aesthetic** (`#09090B` surfaces, `#FAFAFA` crisp foregrounds, restrained semantic status colors):
* **3-Step Closed-Loop Gate Banner (`ExecutionPipelineBanner.tsx`)**: Real-time visibility into `Trial 1/2: Rule-Based`, `Trial 2/2: RL Agent`, side-by-side `Main Agent Evaluation` with `WINNER` badge, and live `Production Execution` status.
* **Side-by-Side Dual 3D Viewports (`DigitalTwin3DView.tsx`)**:
  * **Left — `DIGITAL TWIN MODEL` (`Virtual Simulation & Plan Testing`)**: Driven exclusively by `digital_twin_state` with live trial badges (`SIMULATING 1/2 — RULE-BASED PLAN`, `SIMULATING 2/2 — RL AGENT PLAN`, `VERIFIED — STANDBY`) and an active order-to-line routing overlay.
  * **Right — `PRODUCTION MODEL` (`Physical Factory Execution`)**: Driven exclusively by `production_state` with live status badges (`HOLDING — AWAITING TWIN & AGENT APPROVAL`, `ACTIVE — EXECUTING [WINNER] PLAN`, `IDLE`).
  * Independent camera orbit/zoom controls and fullscreen expand buttons for both viewports, plus dual-model-aware simulation and critical alarm audio.
* **Continuous Threshold-Gradient Telemetry Drawer (`MachineHealth.tsx`, `telemetrySeries.ts`)**:
  * Slide-out right-edge **Graphs** drawer supporting **Asset Drill-Down** (`AreaChart`), **3-Line Comparison** (`LineChart`), **Hopper Level Only**, and **System Mean / Peak Temp** readouts.
  * Uses 500 ms timestamp bucket alignment, per-metric gap-free numeric arrays, `connectNulls={true}`, `isAnimationActive={false}`, and `dot={false}` (zero beaded-dot artifacts).
  * Renders vertical SVG `<linearGradient>` strokes transitioning cleanly from **Blue** (`#3B82F6` Normal) to **Orange** (`#F97316` Warning) to **Red** (`#EF4444` Critical) for both upper-bound metrics (temperature, vibration, current) and lower-bound metrics (hopper fill %).

---

## Repository Structure

```text
autopack-digital-twin/
├── apps/
│   └── operations/                          # React + TypeScript + Vite Operations Portal
│       ├── src/
│       │   ├── App.tsx                      # Main dashboard, WebSocket state sync & audio controller
│       │   ├── components/
│       │   │   ├── twin/
│       │   │   │   ├── DigitalTwin3DView.tsx        # 3D factory viewport (reused for Twin & Production)
│       │   │   │   └── ExecutionPipelineBanner.tsx  # 3-stage Twin -> Evaluation -> Production banner
│       │   │   ├── health/
│       │   │   │   ├── MachineHealth.tsx            # Streaming telemetry & hopper gradient charts
│       │   │   │   ├── telemetrySeries.ts           # 500ms bucketing, gradient stops & system mean
│       │   │   │   └── telemetrySeries.test.ts      # Frontend telemetry unit tests
│       │   │   └── plan/
│       │   │       └── LiveExecutionPlanPanel.tsx   # Active routing, queue & standby panel
│       │   └── utils/
│       │       ├── executionPlan.ts                 # Dual-model view-state & badge derivation
│       │       └── executionPlan.test.ts            # Gate transition & view-state unit tests
│       └── package.json
├── backend/
│   ├── src/
│   │   ├── main.py                          # FastAPI entrypoint, lifespan hydration & /ws/state
│   │   ├── api/routes/                      # REST routes (twin, scenarios, telemetry, orders, auth)
│   │   ├── orchestrator/
│   │   │   └── engine.py                    # ProductionOrchestrator, parallel dispatch & checkpoints
│   │   ├── system/
│   │   │   ├── twin_gate.py                 # TwinExecutionGate (3-stage sequential state machine)
│   │   │   └── lifecycle.py                 # Live server loop, WebSocket broadcast & startup recovery
│   │   ├── agents/
│   │   │   ├── coordinator.py               # BatchPlanningCoordinator (gated & sync pipelines)
│   │   │   ├── plan_contracts.py            # Baseline snapshots, plan schemas & contracts
│   │   │   ├── plan_builder.py              # Shared line availability & plan assembly helpers
│   │   │   ├── rule_based/agent.py          # Parallel fault-aware RuleBasedAgent
│   │   │   ├── rl_agent/ppo_scheduler.py    # PPO RL scheduler, masking & action decoder
│   │   │   └── main_agent/agent.py          # Isolated sandbox evaluator & relative safety validator
│   │   ├── simulation/health/
│   │   │   └── degradation.py               # 19-asset thermal, vibration, current & latch physics
│   │   ├── telemetry/
│   │   │   └── ingestion.py                 # Virtual sensor buffering, noise & history persistence
│   │   ├── scenarios/
│   │   │   └── engine.py                    # LiveScenarioController (34+ fault & demand scenarios)
│   │   └── alarms/
│   │       └── service.py                   # Alarm lifecycle & protective action approvals
│   ├── tests/                               # Pytest suite (unit, agents, simulation, integration, e2e)
│   └── autopack.db                          # Local SQLite persistence (checkpoints, alarms, history)
├── config/
│   └── health_calibration.json              # Sensor noise sigmas, thresholds & ambient baselines
├── firebase.json                            # Firebase Auth & Firestore local emulator configuration
└── .env.example                             # Environment variable template
```

---

## Technology Stack

| Layer | Technologies |
| :--- | :--- |
| **Backend & Real-Time API** | Python 3.10+, FastAPI, Uvicorn, WebSockets (10 Hz dual-state streaming), Pydantic |
| **AI & Optimization** | Proximal Policy Optimization (PPO) RL Agent, Deterministic Rule-Based Scheduler, Sandbox Main Agent Evaluator |
| **Simulation & Physics** | Custom Discrete-Event Factory Orchestrator, Electromechanical/Thermal Degradation Engine, 34+ What-If Scenario Controller |
| **Frontend & 3D Visualization** | React, TypeScript, Vite, Tailwind CSS, Three.js / React Three Fiber, Recharts (SVG gradient streaming charts) |
| **Persistence & Auth** | SQLite (`autopack.db` checkpoints, alarms & telemetry history), Firebase Auth & Firestore (RBAC + Local Emulators) |
| **Testing & Quality** | Pytest (130+ backend tests with Firebase Emulator integration), Vitest (17 frontend unit tests), TypeScript strict build |

---

## Getting Started

### Prerequisites
* **Python 3.10+**
* **Node.js 18+** & **npm**
* **Firebase CLI** (`npm install -g firebase-tools`) + **Java 11+** (required to run local Auth & Firestore emulators)

### 1. Clone & Configure Environment
```bash
git clone [https://github.com/SachinUdupa578/autopack-digital-twin.git](https://github.com/SachinUdupa578/autopack-digital-twin.git)
cd autopack-digital-twin
```

Copy `.env.example` to `.env` and adjust any local ports or emulator variables if needed:
```bash
# macOS / Linux
cp .env.example .env

# Windows PowerShell
Copy-Item .env.example .env
```

### 2. Install Backend Dependencies
```bash
# Create and activate virtual environment
python -m venv .venv

# Windows PowerShell
.\.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate

# Install Python packages
pip install -r backend/requirements.txt
```

### 3. Install Frontend Dependencies
```bash
npm --prefix apps/operations install
```

---

## Running Locally (Full Stack)

Open **three terminals** from the repository root:

### Terminal 1 — Start Firebase Auth & Firestore Emulators
```bash
firebase emulators:start --project autopack-demo --only auth,firestore
```

### Terminal 2 — Start the FastAPI Backend
```bash
# Windows PowerShell
.\.venv\Scripts\python.exe -m uvicorn backend.src.main:app --host 0.0.0.0 --port 8000 --reload

# macOS / Linux
.venv/bin/python -m uvicorn backend.src.main:app --host 0.0.0.0 --port 8000 --reload
```

### Terminal 3 — Start the Operations Portal Frontend
```bash
npm --prefix apps/operations run dev
```

Open the Operations Portal in your browser (typically `http://localhost:5173`).

---

## Key API & WebSocket Endpoints

| Protocol / Route | Purpose |
| :--- | :--- |
| `WS /ws/state` | Real-time 10 Hz stream pushing `digital_twin_state`, `production_state`, `execution_pipeline`, and `fleet_health`. |
| `GET /api/v1/twin/state` | Snapshot of both 3D model states, active gate stage, candidate trial metrics, and evaluation winner. |
| `GET /telemetry/snapshot` | Current 19-asset telemetry readings plus fleet `mean_temperature_c`, `min_temperature_c`, `max_temperature_c`, and `hottest_asset_id`. |
| `GET /telemetry/history` | Time-series telemetry history for Asset Drill-Down, 3-Line Comparison, and Hopper Level charts. |
| `POST /scenarios/live/apply` | Activates a live what-if fault, degradation, or demand-burst scenario. |
| `POST /scenarios/live/restore` | Ends the active scenario, releases critical telemetry latches, resets fault overrides, and restores healthy operation. |

---

## Live Demo Walkthrough

Follow this 3-minute sequence to observe every core feature of the platform:

1. **Verify Clean Baseline**:
   * Confirm all three lines (`Line 1`, `Line 2`, `Line 3`) start healthy at ~25 °C with zero active alarms.
   * Open the right-edge **Graphs** drawer and verify smooth, flat blue baseline lines across Asset Drill-Down and Line Comparison.
2. **Demonstrate the 3-Stage Dual-Model Gate**:
   * Submit a batch of 2–3 orders.
   * Watch the **Left Viewport (`DIGITAL TWIN MODEL`)** execute **Trial 1/2 (`Rule-Based Plan`)**, reset to the exact batch start, and execute **Trial 2/2 (`RL Agent Plan`)** while the **Right Viewport (`PRODUCTION MODEL`)** stays stationary on `HOLDING — AWAITING TWIN & AGENT APPROVAL`.
   * Watch both models pause briefly during **Stage 2 (`Main Agent Evaluation`)** while the top banner compares both runs and highlights the `WINNER`.
   * Watch **Stage 3 (`Production Execution`)** run only the winning plan in parallel across Lines 1–3 on the **Right Viewport**, while the **Left Viewport** remains locked on `VERIFIED — STANDBY`.
3. **Demonstrate Critical Scenario Latching & Safe Fault Bypass**:
   * Activate a Line 1 critical scenario (e.g., `Line 1 Rapid Overheating` or `Line 1 Conveyor Jam`).
   * Open the **Graphs** drawer: confirm Line 1 climbs smoothly into the red Critical zone and **stays latched above Critical** for as long as the scenario remains active (with zero beaded-dot artifacts).
   * Submit 3 new orders while the Line 1 fault is active: confirm both Digital Twin trials automatically mask out Line 1, distribute orders across **both healthy Lines 2 and 3**, pass evaluation as **`SAFE`**, and execute cleanly on the Production Model.
   * Click **Restore / End Scenario**: confirm the latch releases and Line 1 smoothly cools back down toward its ~25 °C normal baseline.

---

## Testing & Verification

### Full Backend Suite (with Firebase Auth & Firestore Emulators)
```bash
# Windows PowerShell
firebase.cmd emulators:exec --project autopack-demo --only auth,firestore ".\.venv\Scripts\python.exe -m pytest backend/tests -q"

# macOS / Linux
firebase emulators:exec --project autopack-demo --only auth,firestore ".venv/bin/python -m pytest backend/tests -q"
```
Covers 130+ unit, agent, simulation, integration, and acceptance tests including:
* Strict 3-stage sequential Twin-to-Production gating & zero simultaneous execution (`test_dual_model_twin_gate.py`)
* Scenario safety classification, relative bypass validation, faulted-line masking & branch deadlock prevention (`test_scenario_safety_and_routing.py`)
* Electromechanical/thermal inertia, bounded noise, critical fault latching & startup orphan-fault recovery (`test_telemetry_physics_and_latching.py`)
* RBAC, Firestore persistence, checkpoint restart integrity, and saga outbox behavior

### Frontend Unit Tests & Production Build
```bash
# Run Vitest unit tests (17 tests: dual-model gate state, gradient series, hopper layout)
npm --prefix apps/operations run test

# Verify TypeScript compilation and Vite production bundle
npm --prefix apps/operations run build
```

---

## License

Developed as a Digital Twin-Based Production Scheduling platform (`autopack-digital-twin`). See repository license terms for usage and distribution details.
