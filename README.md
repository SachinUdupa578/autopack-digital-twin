<div align="center">

# AutoPack Digital Twin

### A closed-loop, multi-agent production scheduling simulator with reinforcement learning, virtual factory physics and live operational telemetry

<p>
  <img src="https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/React-61DAFB?style=for-the-badge&logo=react&logoColor=202124" alt="React" />
  <img src="https://img.shields.io/badge/TypeScript-3178C6?style=for-the-badge&logo=typescript&logoColor=white" alt="TypeScript" />
  <img src="https://img.shields.io/badge/Three.js-111111?style=for-the-badge&logo=threedotjs&logoColor=white" alt="Three.js" />
  <img src="https://img.shields.io/badge/PPO_Reinforcement_Learning-8B5CF6?style=for-the-badge&logoColor=white" alt="PPO reinforcement learning" />
</p>

<p>
  <img src="https://img.shields.io/badge/SIMULATION-2563EB?style=flat-square" alt="Simulation" />
  <img src="https://img.shields.io/badge/SAFETY--GATED-16A34A?style=flat-square" alt="Safety gated" />
  <img src="https://img.shields.io/badge/WHAT--IF_SCENARIOS-F59E0B?style=flat-square" alt="What-if scenarios" />
  <img src="https://img.shields.io/badge/CRITICAL_ALERTS-EF4444?style=flat-square" alt="Critical alerts" />
</p>

<a href="https://github.com/SachinUdupa578/autopack-digital-twin">Repository</a>

</div>

---

## 1. The idea: prove a schedule in the twin before executing it in the production model

AutoPack Digital Twin is a full-stack cyber-physical **factory simulation and scheduling platform** for a multi-line automated packaging and dispensing environment.

For every incoming order batch, the system compares candidate schedules inside an isolated Digital Twin. A Main Agent Coordinator evaluates the plans for safety and operational performance. Only a plan that passes the gate is dispatched to the separate Production Model for simulated execution.

The central design rule is simple:

> **A candidate schedule must be simulated, compared and approved before the production model is allowed to execute it.**

This is not a connection to or controller for real factory machinery. The factory, equipment, sensors, faults and production execution represented here are software models.

## 2. The closed-loop execution gate

The `TwinExecutionGate` and `BatchPlanningCoordinator` enforce three sequential stages. The Digital Twin and Production Model do not execute the same plan at the same time.

```mermaid
flowchart LR
    A([📦 Incoming batch or demand burst]) --> B
    subgraph S1[01 · DIGITAL TWIN SIMULATION]
      B[Clone identical factory snapshot] --> C[Trial 1 · Rule-based scheduler]
      C --> D[Reset to batch-start snapshot]
      D --> E[Trial 2 · PPO reinforcement-learning scheduler]
    end
    subgraph S2[02 · MAIN AGENT EVALUATION]
      E --> F[Compare safety, makespan, throughput and health]
      F --> G{Safe winning plan?}
    end
    subgraph S3[03 · PRODUCTION MODEL EXECUTION]
      G -->|Approved| H[Dispatch winning plan]
      H --> I[Parallel execution across healthy lines]
    end
    G -->|Rejected| J([Blocked · no dispatch])

    classDef twin fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A,stroke-width:1.5px;
    classDef evaluate fill:#EDE9FE,stroke:#7C3AED,color:#3B0764,stroke-width:1.5px;
    classDef production fill:#D1FAE5,stroke:#059669,color:#064E3B,stroke-width:1.5px;
    classDef blocked fill:#FEE2E2,stroke:#DC2626,color:#7F1D1D,stroke-width:1.5px;
    class A,B,C,D,E twin;
    class F,G evaluate;
    class H,I production;
    class J blocked;
```

| Stage | State | Active model | What happens |
|---|---|---|---|
| 1 · Rule-based trial | `TWIN_SIMULATING` | Digital Twin | Runs a deterministic baseline plan in an isolated snapshot. |
| 1 · PPO trial | `TWIN_SIMULATING` | Digital Twin | Resets to the same batch-start state and evaluates the RL plan for an apples-to-apples comparison. |
| 2 · Agent evaluation | `AGENT_EVALUATING` | Both paused | Compares safety, makespan, throughput and equipment health; selects a safe winner. |
| 3 · Production execution | `PRODUCTION_EXECUTING` | Production Model | Executes only the approved winning plan across available lines; the Digital Twin returns to standby. |

The documented visual playback uses approximately 4 seconds for each trial and approximately 2.75 seconds for the evaluation pause. Those timings are presentation behaviour, not real factory cycle-time guarantees.

## 3. The simulated factory at a glance

<details>
<summary><strong>Factory topology and monitored assets</strong></summary>

The simulated plant models three parallel production lines and a shared box-conveyor backbone. The current model documents 19 monitored industrial assets and 3,528 tracked material units.

| Asset group | Role | Example signals |
|---|---|---|
| Feed units | Dispense material into boxes | Hopper level and fill percentage |
| Product conveyors | Move boxes along each production line | Temperature, vibration, current, speed and wear |
| Transfer branches | Connect each line to the shared backbone | Routing state and branch occupancy |
| Main box conveyor | Shared transport backbone | Jam state and conflict-zone occupancy |

Conflict-zone pre-reservation is used at shared branch junctions to prevent opposing box movements from entering a junction in a deadlock-producing order.

</details>

## 4. Core engineering capabilities

### 4.1 Multi-agent scheduling and evaluation

- **Rule-based scheduler:** A deterministic industrial baseline with idle-line preference, order-level concurrency distribution, SKU consolidation and equipment-health filtering.
- **PPO reinforcement-learning scheduler:** Builds a normalized batch-state representation, applies baseline fault/availability action masks and decodes policy actions into complete factory execution plans.
- **Main Agent Coordinator:** Evaluates both candidate plans in isolated sandbox clones before dispatch.
- **Relative safety validation:** Accounts for faults that already existed at rollout start. A plan that safely routes around a pre-existing fault can remain eligible; a plan that introduces a critical fault or dispatches onto unavailable equipment is blocked.

### 4.2 Virtual equipment physics and telemetry

The simulation models equipment condition over time rather than treating sensors as static labels.

| Telemetry channel | What it represents |
|---|---|
| `temperature_c` | Motor / equipment temperature |
| `vibration_mms` | Mechanical vibration |
| `current_amps` | Electrical current draw |
| `conveyor_speed` | Conveyor movement rate |
| `dispenser_rate` | Material dispensing behaviour |
| `hopper_fill_pct` | Remaining hopper material |
| `box_position_mm` | Simulated box position |

The degradation engine models first-order inertia, bounded sensor noise, sustained-load thermal/mechanical strain and cooldown when equipment becomes idle. Protection logic can latch critical conditions and require operator restart approval before an asset is returned to service.

### 4.3 What-if fault and demand scenarios

The scenario engine documents **34+ interactive scenarios**, including:

- Critical equipment faults: rapid overheating, high vibration, overcurrent, conveyor jams, branch obstructions and material-chute blockages.
- Degradation and stock stress: slow-feed behaviour, thermal-cooling degradation, uneven hopper depletion and line imbalance.
- Demand bursts: multi-order spikes evaluated through the same sequential execution gate and distributed only across available healthy lines.

### 4.4 Operations portal and dual 3D views

The React + TypeScript portal presents the Digital Twin and Production Model side by side.

- **Left viewport — Digital Twin:** Shows virtual trial execution, candidate-plan routing and verified standby state.
- **Right viewport — Production Model:** Shows the approved execution plan, hold state, active dispatch or idle state.
- **Execution pipeline banner:** Makes the trial → evaluation → execution stages visible.
- **Machine-health drawer:** Provides asset drill-down, three-line comparison, hopper-level views and system mean/peak temperature readings.
- **Telemetry gradients:** Use blue (`#3B82F6`) for normal, orange (`#F97316`) for warning and red (`#EF4444`) for critical conditions.

## 5. Technology stack

| Layer | Technologies |
|---|---|
| Backend and real-time API | Python 3.10+, FastAPI, Uvicorn, WebSockets, Pydantic |
| Scheduling and AI | PPO reinforcement-learning agent, deterministic rule-based scheduler, Main Agent evaluator |
| Simulation | Custom discrete-event factory orchestrator, virtual equipment degradation and scenario engine |
| Frontend | React, TypeScript, Vite, Tailwind CSS |
| 3D and charts | Three.js / React Three Fiber, Recharts and SVG telemetry gradients |
| Persistence and authentication | SQLite for local checkpoints/history; Firebase Authentication and Firestore for configured identity/data workflows |
| Testing | Pytest, Vitest, Firebase Emulator integration and TypeScript strict build |

The current README documents 130+ backend tests and 17 frontend unit tests. These are project-reported suite sizes, not a claim that the suites were re-run while preparing this documentation.

## 6. System architecture

```mermaid
flowchart TB
    subgraph UI[Operations portal]
      VIEW[React dashboard and dual 3D viewports]
      CHART[Telemetry charts and scenario controls]
    end
    subgraph Services[FastAPI backend]
      API[REST API and WebSocket state stream]
      COORD[BatchPlanningCoordinator]
      GATE[TwinExecutionGate]
      RULE[Rule-based scheduler]
      PPO[PPO scheduler]
      MAIN[Main Agent safety evaluator]
      TWIN[Isolated Digital Twin sandbox]
      PROD[ProductionOrchestrator]
      TELE[Telemetry and degradation engine]
    end
    subgraph Persistence[Persistence and identity]
      DB[(SQLite checkpoints, alarms and history)]
      FB[(Firebase Auth / Firestore when configured)]
    end
    VIEW <--> API
    CHART <--> API
    API --> COORD
    COORD --> GATE
    GATE --> TWIN
    TWIN --> RULE
    TWIN --> PPO
    RULE --> MAIN
    PPO --> MAIN
    MAIN -->|Approved plan| PROD
    PROD --> TELE
    TELE --> API
    API --> DB
    API -. configured identity/data .-> FB

    classDef ui fill:#DBEAFE,stroke:#2563EB,color:#1E3A8A,stroke-width:1.5px;
    classDef orchestration fill:#EDE9FE,stroke:#7C3AED,color:#3B0764,stroke-width:1.5px;
    classDef execution fill:#D1FAE5,stroke:#059669,color:#064E3B,stroke-width:1.5px;
    classDef persistence fill:#F3F4F6,stroke:#64748B,color:#1F2937,stroke-width:1.5px;
    class VIEW,CHART ui;
    class API,COORD,GATE,RULE,PPO,MAIN orchestration;
    class TWIN,PROD,TELE execution;
    class DB,FB persistence;
```

## 7. Repository structure

```text
autopack-digital-twin/
├── apps/
│   └── operations/              # React + TypeScript + Vite operations portal
│       └── src/
│           ├── components/
│           │   ├── twin/         # Dual 3D views and execution pipeline banner
│           │   ├── health/       # Telemetry drawer, charts and series helpers
│           │   └── plan/         # Live execution plan panel
│           └── utils/            # Execution state and view-state helpers
├── backend/
│   ├── src/
│   │   ├── api/routes/           # REST, scenario, telemetry and auth routes
│   │   ├── orchestrator/         # Production orchestration and checkpoints
│   │   ├── system/               # Twin gate and application lifecycle
│   │   ├── agents/               # Rule-based, PPO and Main Agent logic
│   │   ├── simulation/health/    # Virtual equipment degradation
│   │   ├── telemetry/            # Sensor buffering and history
│   │   ├── scenarios/            # Fault and demand scenario engine
│   │   └── alarms/               # Alarm lifecycle and protective actions
│   └── tests/                    # Backend test suites
├── cad/                          # CAD-related project assets
├── config/                       # Equipment health calibration
├── docs/                         # Supporting documentation
├── projects/                     # Project-level resources
├── scripts/                      # Automation and diagnostic scripts
├── .env.example
├── package.json
├── firebase.json
└── README.md
```

## 8. Getting started

### Prerequisites

- Python 3.10 or newer.
- Node.js and npm for the operations portal.
- Git.
- Firebase CLI only when using the repository's Firebase emulator / authentication workflows.

### Configure environment values

Start from the tracked template:

```bash
cp .env.example .env
```

On Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

Review the variable names and comments in `.env.example` before starting services. Do not paste real credentials into the README, source code or committed files.

> **Run-command note:** The repository contains multiple independently run components (backend service and operations frontend). Use the scripts and entrypoints declared by the checked-out `package.json` and backend configuration rather than assuming the frontend and API share one start command.

## 9. Testing and quality checks

The project includes backend tests, frontend unit tests, integration coverage and a strict TypeScript build. The existing project documentation reports 130+ backend tests and 17 frontend unit tests.

Before publishing changes, run the test commands declared by the backend test configuration and `apps/operations/package.json`, and verify that the frontend production build completes. Firebase-dependent tests may require the Firebase Emulator Suite to be available.

## 10. Safety model and scope

AutoPack demonstrates how a digital-twin workflow can compare candidate schedules before execution in a separate production model. Its safety gate is an application-level simulation mechanism—not a certified industrial safety controller.

- The factory topology, physical behaviour, telemetry and faults are simulated.
- The Production Model is a software execution model, not a live PLC or machinery connection.
- PPO output is not dispatched directly; it is evaluated through the gate.
- The simulation's thresholds and outcomes should not be treated as validated real-world engineering limits.
- Real industrial deployment would require domain validation, hardware-in-the-loop testing, independent safety engineering, cybersecurity review and regulatory assessment.

---

<div align="center">

**Simulate first. Evaluate carefully. Execute only the approved plan.**

</div>
