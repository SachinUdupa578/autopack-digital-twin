"""AutoPack Project Management Subsystem.

Supports saving and reopening projects in `.autopack` format (Section 8 and 31).
Saves plant layout configuration, operating conditions, active scheduling agent,
CAD mapping states, and order ledger into a portable JSON package.
"""
from __future__ import annotations

import json
import os
import time
from typing import Dict, Any, Optional
from pathlib import Path

from ..orchestrator.instance import get_orchestrator
from ..db.firestore_client import get_firestore_client
from ..config.settings import get_settings


class ProjectManager:
    """Manages creation, serialization, saving, and reopening of .autopack projects."""

    def __init__(self, projects_dir: Optional[str] = None) -> None:
        if projects_dir is None:
            projects_dir = os.path.normpath(
                os.path.join(os.path.dirname(__file__), "..", "..", "..", "projects")
            )
        self.projects_dir = projects_dir
        os.makedirs(self.projects_dir, exist_ok=True)

    def export_project(self, project_name: str = "default_project") -> Dict[str, Any]:
        """Serializes the entire live AutoPack application state into a project dictionary."""
        orch = get_orchestrator()
        firestore = get_firestore_client()
        settings = get_settings()

        # 1. Project metadata
        meta = {
            "format": "autopack",
            "format_version": "1.0.0",
            "project_name": project_name,
            "exported_at": time.time(),
            "exported_iso": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "platform_version": "10.1.0",
        }

        # 2. Operating conditions
        conditions = {
            "ambient_temp_mdeg": orch.thermal_states[1].t_ambient_mdeg,
            "nominal_dispense_rate": 10,
            "nominal_conveyor_speed": 50.0,
            "active_agent": orch.active_agent_type,
            "clock_multiplier": settings.clock_multiplier,
            "provisional_hold_timeout_s": settings.provisional_hold_timeout_s,
        }

        # 3. Path graph configuration
        graph_nodes = [
            {"node_id": nid, "node_type": str(n.node_type), "line": n.line}
            for nid, n in orch.graph.nodes.items()
        ]
        graph_edges = [
            {
                "edge_id": eid,
                "from_node": e.from_node,
                "to_node": e.to_node,
                "speed_mm_s": e.speed_mm_per_s,
                "capacity": e.capacity,
                "length_mm": e.length_mm,
            }
            for eid, e in orch.graph.edges.items()
        ]

        # 4. Inventory states
        hoppers_state = {}
        for line in (1, 2, 3):
            for pos in (1, 2, 3, 4):
                hid = f"hopper-L{line}-P{pos}"
                avail = len(orch.ledger.available_in_hopper(hid))
                hoppers_state[hid] = avail

        # 5. Orders and transactions
        orders_data = firestore.list_orders()
        wallets_data = firestore.list_wallets()

        return {
            "metadata": meta,
            "conditions": conditions,
            "path_graph": {"nodes": graph_nodes, "edges": graph_edges},
            "inventory": {
                "hoppers": hoppers_state,
                "total_balls": sum(hoppers_state.values()),
                "conservation_verified": orch.ledger.verify_conservation(),
            },
            "orders": orders_data,
            "wallets": wallets_data,
        }

    def save_project_file(self, project_name: str) -> str:
        """Saves current state to a .autopack file on disk."""
        data = self.export_project(project_name)
        safe_name = project_name.replace(" ", "_").lower()
        if not safe_name.endswith(".autopack"):
            safe_name += ".autopack"
        filepath = os.path.join(self.projects_dir, safe_name)
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        return filepath

    def load_project_file(self, filepath_or_name: str) -> Dict[str, Any]:
        """Loads and parses a .autopack project file."""
        if not os.path.isabs(filepath_or_name):
            target = os.path.join(self.projects_dir, filepath_or_name)
            if not target.endswith(".autopack"):
                target += ".autopack"
            if os.path.exists(target):
                filepath = target
            else:
                filepath = filepath_or_name
        else:
            filepath = filepath_or_name

        if not os.path.exists(filepath):
            raise FileNotFoundError(f"Project file not found: {filepath}")

        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)

        if data.get("metadata", {}).get("format") != "autopack":
            raise ValueError("Invalid file format: missing 'autopack' format declaration.")

        return data

    def list_saved_projects(self) -> list[dict]:
        """Lists all .autopack projects in projects directory."""
        if not os.path.exists(self.projects_dir):
            return []
        out = []
        for f in os.listdir(self.projects_dir):
            if f.endswith(".autopack"):
                fp = os.path.join(self.projects_dir, f)
                stat = os.stat(fp)
                out.append({
                    "filename": f,
                    "filepath": fp,
                    "size_bytes": stat.st_size,
                    "modified_at": stat.st_mtime,
                })
        return out


_project_manager: Optional[ProjectManager] = None


def get_project_manager() -> ProjectManager:
    global _project_manager
    if _project_manager is None:
        _project_manager = ProjectManager()
    return _project_manager
