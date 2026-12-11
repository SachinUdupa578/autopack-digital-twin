"""AutoPack Backend — FastAPI application entry point."""
from __future__ import annotations

from contextlib import asynccontextmanager
import asyncio
from typing import Optional
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Query, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path

from .config.settings import get_settings
from .db.database import init_db
from .db.firestore_client import initialize_firestore_client
from .security import validate_and_consume_ws_ticket
from .telemetry.ingestion import get_ingestion_service
from .orchestrator.instance import get_orchestrator

# Routers
from .api.routes import (
    catalogue,
    orders,
    inventory,
    sessions,
    agents,
    telemetry,
    twin,
    scenarios,
    path_graph,
    cad,
    projects,
    auth as auth_router,
    system as system_router,
    alarms as alarms_router,
    history as history_router,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    # Initialize local factory persistence first.
    await init_db()

    # Hydrate orchestrator checkpoint & clear any orphaned scenario fault latches on startup
    try:
        get_orchestrator()
    except Exception:
        pass

    # Connect to the configured Firebase project and verify Firestore.
    # Startup fails explicitly if Firestore is unavailable.
    firestore = initialize_firestore_client(settings)
    app.state.firestore = firestore
    app.state.firestore_ready = True

    try:
        yield
    finally:
        app.state.firestore_ready = False
        # Gracefully stop background lifecycle, batch collector and outbox processor
        try:
            from .system.lifecycle import get_lifecycle_manager
            mgr = get_lifecycle_manager()
            if mgr.state.value not in ("STOPPED", "STOPPING"):
                await mgr.stop()
        except Exception:
            pass
        try:
            from .orders.batch import get_batch_collector
            await get_batch_collector().stop()
        except Exception:
            pass
        try:
            from .outbox.processor import get_outbox_processor
            await get_outbox_processor().stop()
        except Exception:
            pass


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="AutoPack Platform API",
        version="1.0.0",
        description="Digital-Twin-Based Production Scheduling Platform Backend",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # API Routers
    api_prefix = "/api/v1"
    app.include_router(catalogue.router, prefix=api_prefix)
    app.include_router(orders.router, prefix=api_prefix)
    app.include_router(inventory.router, prefix=api_prefix)
    app.include_router(sessions.router, prefix=api_prefix)
    app.include_router(agents.router, prefix=api_prefix)
    app.include_router(telemetry.router, prefix=api_prefix)
    app.include_router(twin.router, prefix=api_prefix)
    app.include_router(scenarios.router, prefix=api_prefix)
    app.include_router(path_graph.router, prefix=api_prefix)
    app.include_router(cad.router, prefix=api_prefix)
    app.include_router(projects.router, prefix=api_prefix)
    app.include_router(auth_router.router, prefix=api_prefix)
    app.include_router(system_router.router, prefix=api_prefix)
    app.include_router(alarms_router.router, prefix=api_prefix)
    app.include_router(history_router.router, prefix=api_prefix)

    # CAD static files (for Three.js / WebAssembly loader)
    cad_dir = Path("cad")
    if cad_dir.exists():
        app.mount("/cad-files", StaticFiles(directory="cad"), name="cad")

    @app.websocket("/ws/state")
    async def websocket_state(
        websocket: WebSocket,
        ticket: Optional[str] = Query(None),
    ):
        """Authenticated WebSocket streaming plant state document (§5.1, §7.2).

        Requires a short-lived, single-use ticket generated via POST /api/v1/ws/ticket.
        """
        if not ticket:
            await websocket.close(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Authentication ticket required",
            )
            return

        # Explicitly validate WebSocket origins when origin header is provided
        origin = websocket.headers.get("origin")
        if origin and settings.cors_origins:
            norm_origin = origin.rstrip("/")
            allowed = any(norm_origin == o.rstrip("/") for o in settings.cors_origins)
            if not allowed:
                await websocket.close(
                    code=status.WS_1008_POLICY_VIOLATION,
                    reason=f"Forbidden origin: {origin}",
                )
                return

        user = validate_and_consume_ws_ticket(ticket)
        if not user:
            await websocket.close(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Invalid or expired authentication ticket",
            )
            return

        if user.get("role") not in {"viewer", "evaluator", "operator", "admin"}:
            await websocket.close(
                code=status.WS_1008_POLICY_VIOLATION,
                reason="Forbidden: WebSocket access requires viewer, evaluator, operator, or admin role",
            )
            return

        await websocket.accept()
        svc = get_ingestion_service()
        try:
            orch = get_orchestrator()
        except Exception:
            orch = None

        from .system.lifecycle import get_lifecycle_manager
        from .system.twin_gate import get_twin_execution_gate
        from .agents.coordinator import get_batch_planning_coordinator
        from .alarms.service import get_alarm_service
        from .scenarios.engine import get_live_scenario_controller
        from .api.routes.orders import get_live_orders_snapshot
        import time as _time

        last_orders_snap_wall = 0.0
        cached_orders_snap: Optional[dict] = None
        last_orch_sig: Optional[tuple] = None

        try:
            while True:
                try:
                    state = svc.twin_state(orchestrator=orch)
                except Exception:
                    state = svc.twin_state(orchestrator=None)

                try:
                    gate = get_twin_execution_gate()
                    coord = get_batch_planning_coordinator()
                    dual = gate.build_dual_payload(
                        base_production_state=state,
                        queued_batches_count=len(coord._queue),
                    )
                    state["digital_twin_state"] = dual["digital_twin_state"]
                    state["production_state"] = dual["production_state"]
                    state["execution_pipeline"] = dual["execution_pipeline"]
                except Exception:
                    pass

                try:
                    now_wall = _time.monotonic()
                    orch_sig = (
                        len(orch.orders),
                        len(orch.pending_batches),
                        len(orch.completed_records),
                    ) if orch is not None else None
                    if (
                        cached_orders_snap is None
                        or orch_sig != last_orch_sig
                        or (now_wall - last_orders_snap_wall) >= 0.5
                    ):
                        cached_orders_snap = await get_live_orders_snapshot(
                            orchestrator=orch,
                            include_ops_merge=True,
                        )
                        last_orders_snap_wall = now_wall
                        last_orch_sig = orch_sig
                    if cached_orders_snap is not None:
                        state["orders_summary"] = cached_orders_snap["orders_summary"]
                        state["active_orders"] = cached_orders_snap["active_orders"]
                except Exception:
                    pass

                try:
                    mgr = get_lifecycle_manager()
                    alarm_svc = get_alarm_service()
                    scen_ctrl = get_live_scenario_controller()
                    active_alarms = alarm_svc.list_alarms(state="ACTIVE")
                    state["system_state"] = mgr.state.value
                    state["server_ts_ms"] = int(_time.time() * 1000)
                    state["active_scenario"] = scen_ctrl.active_scenario
                    state["alarms_summary"] = {
                        "active": alarm_svc.active_count,
                        "critical_active": sum(1 for a in active_alarms if a.get("severity") == "CRITICAL"),
                        "latest_critical": next((a for a in active_alarms if a.get("severity") == "CRITICAL"), None),
                    }
                    interval_s = 0.1 if mgr.is_running else 0.5
                except Exception:
                    interval_s = 0.1

                await websocket.send_json(state)
                await asyncio.sleep(interval_s)
        except WebSocketDisconnect:
            pass
        except Exception:
            pass

    @app.get("/health")
    async def health():
        from .system.lifecycle import get_lifecycle_manager
        try:
            mgr = get_lifecycle_manager()
            runtime_state = mgr.state.value
        except Exception:
            runtime_state = "UNKNOWN"
        return {
            "status": "healthy",
            "service": "AutoPack Platform API",
            "version": "10.1.0",
            "runtime_state": runtime_state,
            "lines": 3,
            "hoppers": 12,
            "balls": 3528,
        }

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn
    settings = get_settings()
    uvicorn.run(app, host=settings.host, port=settings.port)
