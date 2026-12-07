# AutoPack Digital Twin — Assumptions Log

> Every assumption made in the absence of explicit client/spec data is recorded here with its provenance, impact, and open-question reference.  
> **Action required:** Client to review and confirm/correct all UNCONFIRMED assumptions before M1.

---

## Status Key

| Status | Meaning |
|---|---|
| ⚠️ UNCONFIRMED | Assumed value — needs client sign-off |
| ✅ CONFIRMED | Client or document has confirmed this |
| ❌ WRONG | Assumption was incorrect — see correction |

---

## Physical Plant Assumptions

| ID | Parameter | Assumed Value | Unit | Provenance | Status | OQ Ref |
|---|---|---|---|---|---|---|
| A-001 | CAD unit to real-world scale | 1 mm = 1 mm (1:1) | — | CAD labelling convention | ⚠️ UNCONFIRMED | OQ-01 |
| A-002 | Hopper capacity | 50 kg per hopper | kg | Industry typical | ⚠️ UNCONFIRMED | OQ-04 |
| A-003 | Dispense rate | 2 kg/min per active dispenser | kg/min | Industry typical | ⚠️ UNCONFIRMED | OQ-05 |
| A-004 | Hopper refill rate | 100 kg/min | kg/min | Industry typical | ⚠️ UNCONFIRMED | — |
| A-005 | Conveyor belt nominal speed | 0.5 m/s | m/s | SPEC §24 | ⚠️ UNCONFIRMED | — |
| A-006 | Conveyor acceleration | 0.1 m/s² | m/s² | Industry typical | ⚠️ UNCONFIRMED | — |
| A-007 | Conveyor start-up time | 5 s | s | Derived from A-005/A-006 | ⚠️ UNCONFIRMED | — |
| A-008 | Changeover time (same line) | 30 s | s | Industry typical | ⚠️ UNCONFIRMED | OQ-09 |
| A-009 | Low-level alarm threshold | 20% | % fill | SPEC §11.2 | ⚠️ UNCONFIRMED | — |
| A-010 | Critical-level alarm threshold | 10% | % fill | SPEC §11.2 | ⚠️ UNCONFIRMED | — |
| A-011 | Sensor update frequency | 1 Hz | Hz | Industry typical | ⚠️ UNCONFIRMED | — |
| A-012 | Level sensor noise (σ) | 0.5% fill | % | Gaussian noise model | ⚠️ UNCONFIRMED | — |
| A-013 | Products per line | 4 (P1, P2, P3, P4) | — | SPEC §1.4 | ✅ CONFIRMED | — |
| A-014 | Number of production lines | 3 | — | SPEC §1.1 | ✅ CONFIRMED | — |
| A-015 | Total hoppers | 12 (4 × 3 lines) | — | SPEC §1.4 + CAD | ✅ CONFIRMED | — |

---

## CAD / Software Assumptions

| ID | Parameter | Assumed Value | Provenance | Status | OQ Ref |
|---|---|---|---|---|---|---|
| A-101 | Product-to-X-position mapping | x=−60→P1, x=−20→P2, x=+20→P3, x=+60→P4 | DEC-006 | ⚠️ UNCONFIRMED | OQ-02 |
| A-102 | 9 Storage CAD meshes are coincident duplicates | True | CAD coordinate analysis | ⚠️ UNCONFIRMED | OQ-06 |
| A-103 | Return belt labelled "shared" (not Line 4) | True | Naming convention | ⚠️ UNCONFIRMED | OQ-08 |
| A-104 | CAD Z-axis is cross-line direction | True | DEC-004, CAD analysis | ✅ CONFIRMED by analysis | — |
| A-105 | Line 1 Z-centre = 10 mm | True | CAD mesh 0 center_z | ✅ CONFIRMED by CAD | — |
| A-106 | Line 2 Z-centre = −47 mm | True | CAD mesh 61 center_z | ✅ CONFIRMED by CAD | — |
| A-107 | Line 3 Z-centre = −104 mm | True | CAD mesh 62 center_z | ✅ CONFIRMED by CAD | — |

---

## Infrastructure Assumptions

| ID | Parameter | Assumed Value | Provenance | Status | OQ Ref |
|---|---|---|---|---|---|---|
| A-201 | Sensor protocol | MQTT (Mosquitto) | SPEC §10.1 | ⚠️ UNCONFIRMED | OQ-03 |
| A-202 | PLC/SCADA system | Unknown | — | ⚠️ UNCONFIRMED | OQ-07 |
| A-203 | Time-series database | InfluxDB 2.x | DEC-001 | ⚠️ UNCONFIRMED | — |
| A-204 | State cache | Redis 7 | DEC-001 | ⚠️ UNCONFIRMED | — |
| A-205 | Config database (dev) | SQLite | SPEC §4.2 | ⚠️ UNCONFIRMED | — |
| A-206 | Config database (prod) | PostgreSQL | SPEC §4.2 | ⚠️ UNCONFIRMED | — |
| A-207 | Deployment target | Single-node Docker | SPEC §16 | ⚠️ UNCONFIRMED | — |

---

## Production Targets (all UNCONFIRMED)

| ID | Parameter | Assumed Value | Provenance |
|---|---|---|---|
| A-301 | P1 target throughput | To be provided by client | — |
| A-302 | P2 target throughput | To be provided by client | — |
| A-303 | P3 target throughput | To be provided by client | — |
| A-304 | P4 target throughput | To be provided by client | — |
| A-305 | Shift duration | 8 hours | Typical | 

---

## How Assumptions Are Used

All assumed physical values are stored in `config/thresholds.yaml` and `config/products.yaml`. Changing them requires only a config edit, not a code change. No assumed value is hardcoded.

All assumed product mappings are stored in `config/products.yaml`. The `cad_mapping.json` flags `proposed_product` fields as ASSUMED.
