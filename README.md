# AutoPack Digital Twin — Production Scheduling Platform

An enterprise-grade **Digital Twin-Based Production Scheduling** platform featuring a closed-loop **Digital Twin vs. Production** sequential execution architecture, multi-agent scheduling (**Rule-Based** vs. **PPO Reinforcement Learning**), real-time 3D factory visualization, and physics-driven telemetry with fault-scenario latching.

---

## Core Architecture: 3-Stage Sequential Execution Gate

To guarantee safe, verifiable scheduling decisions before touching the physical factory floor, all live order batches pass through a strict non-simultaneous **`TwinExecutionGate`**:

1. **Stage 1 — Digital Twin Simulation (`TWIN_SIMULATING`)**
   - When a batch of orders arrives, the **Production Model** holds idle (`HOLDING — AWAITING TWIN & AGENT APPROVAL`).
   - The **Digital Twin Model** clones the exact current factory state into isolated sandboxes and visibly executes **both** candidate plans sequentially for the same batch:
     - **Trial 1/2:** `Rule-Based Agent`
     - **Trial 2/2:** `RL Agent (PPO)`
2. **Stage 2 — Main Agent Evaluation (`AGENT_EVALUATING`)**
   - Both 3D models pause while the **Main Agent** compares projected makespan, throughput, load balance, and relative safety (verifying that plans avoid faulted lines and introduce zero new critical faults or protected stops).
   - The winning safe plan is selected and highlighted in the live pipeline banner.
3. **Stage 3 — Production Execution (`PRODUCTION_EXECUTING`)**
   - Only the approved winning plan is dispatched to the **Production Model**, executing in real time with parallel multi-line dispatch across all healthy lines (Lines 1–3).
   - The **Digital Twin Model** remains strictly on `VERIFIED — STANDBY` so both models never execute the same plan simultaneously.

---

## Key Features

- **Dual 3D Factory Viewports:** Side-by-side **Digital Twin Model** (virtual simulation & plan testing) and **Production Model** (physical floor execution) with independent camera controls, fullscreen mode, and live order-to-line routing overlays.
- **Multi-Agent Scheduling & Parallel Dispatch:**
  - `RuleBasedAgent` with idle-line preference, concurrency penalties, and fault-aware routing.
  - `RLAgent` (PPO) with action masking and multi-line load balancing.
  - `MainAgent` / `BatchPlanningCoordinator` enforcing relative sandbox safety evaluation and deadlock-free branch-junction reservations.
- **Physics-Driven Telemetry & What-If Scenarios:**
  - Realistic electromechanical inertia, bounded sensor noise, sustained-runtime thermal/mechanical climb, and smooth idle cooldown.
  - **34 What-If Scenarios** (overheating, bearing vibration, overcurrent, conveyor jams, demand spikes, hopper depletion) with **Critical Scenario Latching**—faulted metrics stay pinned above Critical until the scenario is explicitly ended, while orphaned faults automatically recover on restart.
- **Monochrome Enterprise Dark UI & Telemetry Graphs:**
  - High-contrast dark interface (`#09090B` surfaces, `#FAFAFA` primary controls) reserving semantic colors strictly for live health, alarms, and `P1`–`P4` product indicators.
  - Right-docked **Graphs** drawer with smooth, continuous (`dot={false}`) vertical threshold-gradient lines transitioning **Blue → Orange → Red** across both upper-bound metrics (temperature, vibration, current) and lower-bound metrics (hopper levels), plus fleet-wide `Sys Mean Temp` and `Peak` tracking.
- **Procedural Simulation Audio:** Synthesized Web Audio motor/roller hum tuned to active belt speeds with automatic idle fade-out and independent critical alarm cues.

---

## Tech Stack

| Layer | Technologies |
|---|---|
| **Backend** | Python, FastAPI, WebSockets, SQLite (`autopack.db`), PyTorch / PPO, Pytest |
| **Frontend (`apps/operations`)** | React, TypeScript, Vite, Tailwind CSS, Three.js, Recharts, Vitest |
| **Auth & Cloud Emulation** | Firebase Auth & Firestore Emulators |

---

## Repository Structure

```text
scheduling-digital-twin/
├── apps/
│   └── operations/          # React + TypeScript Operations Portal (Dual 3D views, Graphs, Agents Dashboard)
├── backend/
│   ├── src/
│   │   ├── agents/          # RuleBasedAgent, RLAgent (PPO), MainAgent, BatchPlanningCoordinator
│   │   ├── alarms/          # Protection actions & alarm lifecycle
│   │   ├── api/             # FastAPI REST routes & WebSocket state streaming
│   │   ├── orchestrator/    # ProductionOrchestrator, parallel dispatch, physics stepping
│   │   ├── scenarios/       # 34 What-If scenarios & LiveScenarioController
│   │   ├── simulation/      # Degradation physics, health calibration, CAD path graph
│   │   ├── system/          # TwinExecutionGate & SystemLifecycleManager
│   │   └── telemetry/       # Sensor ingestion & fleet health aggregation
│   └── tests/               # Unit, agent, simulation, and integration test suites
└── config/
    └── health_calibration.json
```

---

## Getting Started

### Prerequisites
- **Python 3.10+** (with virtual environment `.venv`)
- **Node.js 18+** & `npm`
- **Firebase CLI** *(optional, for running full Auth + Firestore emulator tests)*

### 1. Clone the Repository
```bash
git clone https://github.com/SachinUdupa578/autopack-digital-twin.git
cd autopack-digital-twin
```

### 2. Backend Setup & Run
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r backend/requirements.txt

# Start the FastAPI backend server
uvicorn backend.src.main:app --reload --port 8000
```

### 3. Frontend Setup & Run (`apps/operations`)
```powershell
npm --prefix apps/operations install
npm --prefix apps/operations run dev
```

Open the Operations Portal in your browser (default: `http://localhost:5173`).

---

## Running Tests

### Frontend Tests & Build
```powershell
npm --prefix apps/operations run test
npm --prefix apps/operations run build
```

### Backend Tests (Offline Suite)
```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests/unit -q
```

### Full Backend Suite (with Firebase Auth & Firestore Emulators)
```powershell
firebase emulators:exec --project autopack-demo --only auth,firestore ".\.venv\Scripts\python.exe -m pytest backend/tests -q"
```

---

## Live Demo Walkthrough

1. **Normal Parallel Execution:** Submit a batch of 2–3 orders. Observe **Trial 1/2 (`Rule-Based`)** and **Trial 2/2 (`RL Agent`)** run sequentially on the **Digital Twin Model (left)** while the **Production Model (right)** holds idle, followed by **Main Agent Evaluation** and parallel 3-line execution on **Production (right)**.
2. **Fault Resilience & Bypass Routing:** Trigger a critical Line 1 scenario (e.g., *Line 1 Rapid Overheating*). Open the right-edge **Graphs** tab to see Line 1's temperature smoothly transition into the Red Critical zone and stay latched. Submit 3 orders—both candidate plans safely bypass Line 1, distribute across healthy **Lines 2 and 3**, pass evaluation as `SAFE`, and execute on Production.
3. **Clean Recovery:** End the scenario and watch Line 1 smoothly cool back toward nominal ambient baseline (`~25 °C`).
