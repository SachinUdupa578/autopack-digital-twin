# AutoPack Digital Twin — Commissioning Guide

> **Audience:** Operations / IT team  
> **Prerequisites:** Docker, Git, network access to PLC/sensor infrastructure

---

## 1. Prerequisites

| Software | Version | Notes |
|---|---|---|
| Docker | 24+ | With Docker Compose v2 |
| Git | 2.40+ | For repo cloning |
| Python | 3.11+ | Only if running outside Docker |
| Node.js | 20 LTS | Only if building frontend outside Docker |

---

## 2. First-time Installation

### 2.1 Clone the repository

```bash
git clone <repo-url> scheduling-digital-twin
cd scheduling-digital-twin
```

### 2.2 Configure environment

```bash
cp .env.example .env
```

Edit `.env` and fill in:

| Variable | Description | Example |
|---|---|---|
| `MQTT_BROKER_HOST` | MQTT broker IP/hostname | `192.168.1.100` |
| `MQTT_BROKER_PORT` | MQTT broker port | `1883` |
| `MQTT_USERNAME` | MQTT username (if auth enabled) | `autopack` |
| `MQTT_PASSWORD` | MQTT password | `<secret>` |
| `INFLUXDB_URL` | InfluxDB URL | `http://localhost:8086` |
| `INFLUXDB_TOKEN` | InfluxDB API token | `<secret>` |
| `INFLUXDB_ORG` | InfluxDB organisation | `autopack` |
| `INFLUXDB_BUCKET` | InfluxDB bucket | `autopack_prod` |
| `REDIS_URL` | Redis connection URL | `redis://localhost:6379` |
| `API_SECRET_KEY` | API bearer token (generate randomly) | `<secret>` |
| `LOG_LEVEL` | Log verbosity | `INFO` |

> **CAUTION:** Never commit `.env` to git. It is listed in `.gitignore`.

### 2.3 Start infrastructure services

```bash
docker compose up -d influxdb redis mosquitto
```

Wait for all services to report healthy:

```bash
docker compose ps
```

### 2.4 Initialise InfluxDB

```bash
docker compose run --rm api python -m autopack.setup.init_influx
```

### 2.5 Start the application

```bash
docker compose up -d
```

---

## 3. Configuration

### 3.1 Production lines

Edit `config/lines.yaml` to match the physical installation:

```yaml
lines:
  line1:
    name: "Line 1"
    z_offset_mm: 10        # from CAD
    conveyor_speed_mps: 0.5
    products: [P1, P2, P3, P4]
  line2:
    name: "Line 2"
    z_offset_mm: -47
    conveyor_speed_mps: 0.5
    products: [P1, P2, P3, P4]
  line3:
    name: "Line 3"
    z_offset_mm: -104
    conveyor_speed_mps: 0.5
    products: [P1, P2, P3, P4]
```

### 3.2 Products

Edit `config/products.yaml`:

```yaml
products:
  P1:
    name: "Product 1"           # Replace with actual product name
    density_kg_per_unit: 0.5    # ASSUMED — confirm with client
    hopper_capacity_kg: 50      # ASSUMED — confirm with client
    dispense_rate_kg_per_min: 2 # ASSUMED — confirm with client
    x_position_mm: -60          # From CAD (DEC-006 — confirm with client)
  P2:
    name: "Product 2"
    density_kg_per_unit: 0.5
    hopper_capacity_kg: 50
    dispense_rate_kg_per_min: 2
    x_position_mm: -20
  P3:
    name: "Product 3"
    density_kg_per_unit: 0.5
    hopper_capacity_kg: 50
    dispense_rate_kg_per_min: 2
    x_position_mm: 20
  P4:
    name: "Product 4"
    density_kg_per_unit: 0.5
    hopper_capacity_kg: 50
    dispense_rate_kg_per_min: 2
    x_position_mm: 60
```

### 3.3 Alarm thresholds

Edit `config/thresholds.yaml`:

```yaml
hopper_low_pct: 20       # WARNING alarm
hopper_critical_pct: 10  # CRITICAL alarm
sensor_timeout_s: 5
schedule_overrun_pct: 10
```

---

## 4. CAD Mapping Approval

Before the 3-D visualisation can correctly label components, the CAD mapping must be approved:

1. Open `http://localhost:3000` and navigate to **CAD Mapping** view.
2. For each component listed with `approval_state: PENDING`:
   - Verify the `proposed_role`, `proposed_line`, and (for hoppers) `proposed_product`.
   - Correct any misclassifications using the edit form.
   - Click **Approve**.
3. Alternatively, edit `cad/cad_mapping.json` directly and change `"approval_state": "PENDING"` to `"approval_state": "APPROVED"` for each verified entry.
4. Restart the application or call `POST /api/v1/cad/reload` to reload the mapping.

> **Priority items for approval:** The 12 hopper entries (component_id pattern `line{N}_hopper_P{M}`) and the product assignment mapping.

---

## 5. Sensor Integration

### 5.1 MQTT topic conventions

Sensors must publish on topics matching:

```
autopack/{line_id}/{product_id}/level     → float 0-100 (% fill)
autopack/{line_id}/conveyor/speed         → float m/s
autopack/{line_id}/{product_id}/dispenser → bool (0/1)
autopack/plc/heartbeat                    → timestamp (epoch ms)
```

Where:
- `{line_id}` = `line1`, `line2`, `line3`
- `{product_id}` = `P1`, `P2`, `P3`, `P4`

### 5.2 Testing sensor connectivity

```bash
# Subscribe to all autopack topics (requires mosquitto-clients)
mosquitto_sub -h $MQTT_BROKER_HOST -t "autopack/#" -v
```

### 5.3 Fallback to simulation mode

If the MQTT broker is unreachable or no messages arrive within 10 s of startup, the system automatically falls back to **simulation mode**. This is logged at WARNING level and shown in the dashboard header.

---

## 6. Operational Procedures

### 6.1 Starting the system

```bash
docker compose up -d
```

### 6.2 Stopping the system

```bash
docker compose down
```

### 6.3 Viewing logs

```bash
docker compose logs -f api        # Backend API
docker compose logs -f twin       # Digital twin engine
docker compose logs -f scheduler  # Scheduler
```

### 6.4 Reloading configuration (without restart)

```bash
curl -X POST http://localhost:8000/api/v1/admin/reload-config \
  -H "Authorization: Bearer $API_SECRET_KEY"
```

### 6.5 Reloading CAD mapping

```bash
curl -X POST http://localhost:8000/api/v1/cad/reload \
  -H "Authorization: Bearer $API_SECRET_KEY"
```

### 6.6 Clearing alarms

Acknowledged in the UI (Alarms page → Acknowledge) or via API:

```bash
curl -X POST http://localhost:8000/api/v1/alarms/{alarm_id}/acknowledge \
  -H "Authorization: Bearer $API_SECRET_KEY"
```

---

## 7. Backup & Recovery

### 7.1 InfluxDB backup

```bash
docker compose exec influxdb influx backup /backup/$(date +%Y%m%d)
docker compose cp influxdb:/backup ./backups/influxdb/
```

### 7.2 SQLite backup (dev)

```bash
cp data/autopack.db backups/autopack_$(date +%Y%m%d).db
```

### 7.3 Configuration backup

Configuration is in git. Ensure `local.yaml` and `.env` are backed up separately.

---

## 8. Troubleshooting

| Symptom | Likely cause | Resolution |
|---|---|---|
| Dashboard shows "Simulation mode" | MQTT broker unreachable | Check `MQTT_BROKER_HOST` in `.env`; check broker is running |
| All hoppers show 0% | Sensor topics not matching | Check MQTT topic format in §5.1; verify sensor firmware |
| 3-D model not loading | GLB file missing or corrupt | Verify `cad/factory_assembly.glb` exists; re-export if needed |
| Component labels wrong in 3D view | CAD mapping not approved | Follow §4 approval procedure |
| API returns 401 | Wrong API key | Check `Authorization: Bearer <token>` header |
| High latency (> 500 ms) | Redis or twin engine slow | Check `docker compose ps`; check Redis memory |
| InfluxDB write errors | Bucket/token mismatch | Re-run `init_influx` script |

---

## 9. Contacts

| Role | Name | Contact |
|---|---|---|
| Technical lead | TBD | TBD |
| Operations | TBD | TBD |
| CAD model owner | TBD | TBD |
