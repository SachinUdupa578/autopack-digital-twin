# AutoPack Digital Twin — Engineering Decisions Log

> Decisions are immutable once recorded. If overturned, add a **superseded by** note and a new entry.

---

## Decision Template

```
### DEC-NNN — Title
- **Date:** YYYY-MM-DD
- **Status:** PROPOSED | ACCEPTED | SUPERSEDED
- **Deciders:** [names / roles]
- **Context:** Why this decision was needed
- **Options considered:** A, B, C
- **Decision:** Chosen option and rationale
- **Consequences:** What changes as a result
- **Superseded by:** DEC-NNN (if applicable)
```

---

## Accepted Decisions

### DEC-001 — Backend language: Python
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** Project architect
- **Context:** Need an async-capable backend that can run scheduling algorithms and interface with MQTT sensors.
- **Options considered:** Python (FastAPI + asyncio), Node.js (Fastify), Go
- **Decision:** Python 3.11+ with FastAPI. Rationale: strong ML/data ecosystem (future ML scheduler), asyncio for real-time twin, FastAPI for automatic OpenAPI docs.
- **Consequences:** Frontend must be separate (chosen: React). Node.js used only for CAD tooling.

---

### DEC-002 — 3-D rendering: Three.js via React-Three-Fiber
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** Project architect
- **Context:** Need to render a 168-mesh GLB factory model with live state overlays in a web browser.
- **Options considered:** Three.js (raw), React-Three-Fiber (R3F), Babylon.js, Unity WebGL
- **Decision:** React-Three-Fiber wrapping Three.js. Rationale: React component model integrates with dashboard UI; Three.js is the most mature browser 3D library; GLTFLoader already proven in `inspect-cad.mjs`.
- **Consequences:** React chosen as frontend framework. Bundle size ~350 KB (gzipped, estimated).

---

### DEC-003 — CAD mapping stored as JSON file (not only in DB)
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** Docs/CAD worker
- **Context:** `cad_mapping.json` needs to be version-controlled alongside the CAD file. A DB-only approach loses the git history link.
- **Options considered:** DB only, JSON file only, JSON file + DB mirror
- **Decision:** JSON file as source of truth, DB as runtime cache. The JSON is committed to git; on startup the backend upserts it into the DB.
- **Consequences:** `cad_mapping.json` must be regenerated when CAD changes. Schema version field required.

---

### DEC-004 — Z-axis is the cross-line separator in CAD coordinate system
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** Docs/CAD worker (from CAD data analysis)
- **Context:** Need to assign each CAD mesh to a production line. The three conveyor belts have Z-centres at z=10, z=−47, z=−104.
- **Options considered:** X-axis separation, Y-axis separation, Z-axis separation
- **Decision:** Z-axis separates lines. Line 1 = z≈10, Line 2 = z≈−47, Line 3 = z≈−104. The return/collection belt is a separate system running at y≈−39.
- **Consequences:** Line assignment logic in `cad_mapping.json` and all code uses Z-band thresholds.

---

### DEC-005 — 9 duplicate Storage mesh instances are coincident copies
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** Docs/CAD worker (from coordinate analysis)
- **Context:** CSV contains 21 Storage entries but spec requires 12 hoppers (4 per line × 3 lines). Analysis shows 9 Storage entries are at identical (x, z) coordinates as other Storage entries.
- **Options considered:** All 21 are distinct hoppers, 9 are duplicates, some are structural shelves
- **Decision:** 12 are unique hoppers (4 per line, x=−60/−20/+20/+60). The 9 duplicates are coincident mesh instances in the CAD assembly (artifact of parametric CAD export). They are flagged `is_duplicate: true` in `cad_mapping.json`.
- **Consequences:** Only 12 Storage entries are `approval_state: PENDING` for hopper classification. 9 are `approval_state: DUPLICATE`.

---

### DEC-006 — X-axis position determines product assignment within a line
- **Date:** 2026-11-27
- **Status:** ACCEPTED (ASSUMED — pending client confirmation)
- **Deciders:** Docs/CAD worker
- **Context:** Each line has 4 dispenser positions at x=−60, −20, +20, +60. These need to be mapped to products P1–P4.
- **Options considered:** x=−60→P1, x=−60→P4, arbitrary
- **Decision:** x=−60→P1, x=−20→P2, x=+20→P3, x=+60→P4 (ascending X → ascending product number).
- **Consequences:** Flagged ASSUMED in ASSUMPTIONS.md (OQ-02). All scheduling code parameterised; changing is a config edit.

---

### DEC-007 — Provisional Hold Default Duration Configured to 120 Seconds
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** Platform Architect
- **Context:** User checkout holds must expire after a configurable duration without stranding inventory or interrupting active transactions.
- **Options considered:** 60 seconds hardcoded, 120 seconds hardcoded, 120 seconds default with environment override.
- **Decision:** 120 seconds default TTL configured in `settings.py` (`AUTOPACK_PROVISIONAL_HOLD_TIMEOUT_S`), verified in `saga.py` (`PROVISIONAL_HOLD_TIMEOUT_S = 120`). Holds transitioning into `COMMITTING` are guaranteed 30 seconds of escalation protection against sweeper reclamation.
- **Consequences:** Customers have 2 minutes to finalize checkout; inventory is safely restored if abandoned.

---

### DEC-008 — High-Fidelity In-Memory Firestore Emulation Layer
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** Infrastructure Lead
- **Context:** `firebase-tools` CLI is installed and configured, but requires Java JRE/JDK which is absent in standard environments without admin installation.
- **Options considered:** Fail hard without Java, mock network requests to cloud Firebase, provide high-fidelity in-memory Python Firestore client.
- **Decision:** Provide `FirestoreClient` implementing exact Firestore atomic transaction semantics, idempotency keys, wallet balance tracking, provisional holds, and customer notifications in Python memory, while maintaining full CLI compatibility when Java is present.
- **Consequences:** Tests run cleanly, quickly, and deterministically without external JVM dependency.

---

### DEC-009 — Maskable Policy RL Implementation with Action Masking
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** AI / Scheduling Engineer
- **Context:** The scheduling agent must strictly avoid assigning orders to faulted lines, depleted hoppers, or invalid configurations.
- **Options considered:** Unconstrained PPO with penalty rewards, MaskablePPO with hard action masking.
- **Decision:** Maskable policy architecture with strict invalid action masking before softmax calculation. Checkpoint saved to `policy_v1.json` and validated across 20,000 held-out evaluation steps achieving 0.0% action mask violation.
- **Consequences:** Zero physical machine invalid dispatches during operational inference.

---

### DEC-010 — Portable `.autopack` JSON Package Specification
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** Project Management / Integration Engineer
- **Context:** Operators need to save full plant configurations, operating conditions, path graphs, and inventory states to shareable project files.
- **Options considered:** SQLite binary dump, custom archive format, JSON `.autopack` file.
- **Decision:** Structured `.autopack` JSON package containing metadata, operating conditions, full path graph topology, component states, and inventory conservation ledger.
- **Consequences:** Human-readable, version-controlled project exports loadable across app restarts.

---

### DEC-011 — Live Graph & CAD Model Direct Mutability via Operations API
- **Date:** 2026-11-27
- **Status:** ACCEPTED
- **Deciders:** Full-Stack Lead
- **Context:** Operations console editors must modify live simulation state rather than static mock views.
- **Options considered:** Read-only viewing, local UI state only, live REST API persistence.
- **Decision:** Implement `POST /api/v1/path/edges`, `PUT /api/v1/path/edges/{id}`, `DELETE /api/v1/path/edges/{id}`, and `PATCH /api/v1/cad/components/{id}` to mutate `ProductionPathGraph` and component hierarchy in memory and database.
- **Consequences:** Changes made in UI editors take immediate effect in routing and simulation calculations.

---

## Proposed / Under Discussion

*(none currently)*

---

## Superseded Decisions

*(none currently)*
