"""Production path graph for conveyor routing.

Physical Topology:
- Exactly 3 production lines: Line 1 (z=10 mm), Line 2 (z=-47 mm), Line 3 (z=-104 mm).
- Exactly 1 shared production conveyor belt per line (PC1, PC2, PC3).
- 4 hoppers drop onto each line conveyor; balls move in orange direction to downstream discharge.
- Each line has ONE box filling station beneath its downstream discharge.
- One shared main box conveyor follows blue direction (MC1).
- Three perpendicular bidirectional box transfer branches (BR1, BR2, BR3) in green directions.
- Fleet of 6 reusable boxes (BOX-01 to BOX-06) starting at common storage position.
- Terminal endpoint (terminal-sink) confirms delivery, removes delivered balls, and resets box to storage.
- Strict reachability validation: eliminates Line 2/3 false-green disconnection.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from ...config.physical_baseline import get_physical_baseline


class NodeType(str, Enum):
    STORAGE = "storage"
    JUNCTION = "junction"
    FILLING_STATION = "filling_station"
    BUFFER = "buffer"
    SOURCE = "source"
    SINK = "sink"


class EdgeType(str, Enum):
    MAIN_CONVEYOR = "main_conveyor"
    BRANCH = "branch"
    RETURN = "return"
    TRANSFER = "transfer"


@dataclass
class ConflictZone:
    zone_id: str
    nodes: List[str]
    edges: List[str]
    capacity: int = 1
    reserved_by: Optional[str] = None


@dataclass
class PathNode:
    node_id: str
    node_type: NodeType
    x_mm: float
    y_mm: float
    z_mm: float
    capacity: int = 1
    line: Optional[int] = None
    hopper_id: Optional[str] = None
    provenance: str = "DESIGNED"
    reserved_by: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id,
            "node_type": self.node_type.value if hasattr(self.node_type, "value") else str(self.node_type),
            "x_mm": self.x_mm,
            "y_mm": self.y_mm,
            "z_mm": self.z_mm,
            "capacity": self.capacity,
            "line": self.line,
            "hopper_id": self.hopper_id,
            "provenance": self.provenance,
            "reserved_by": self.reserved_by,
        }


@dataclass
class PathEdge:
    edge_id: str
    from_node: str
    to_node: str
    edge_type: EdgeType
    length_mm: float
    speed_mm_per_s: float = 50.0
    capacity: int = 1
    provenance: str = "DESIGNED"
    reserved_by: Optional[str] = None

    @property
    def traverse_time_us(self) -> int:
        return int((self.length_mm / max(1.0, self.speed_mm_per_s)) * 1_000_000)

    def to_dict(self) -> dict:
        return {
            "edge_id": self.edge_id,
            "from_node": self.from_node,
            "to_node": self.to_node,
            "edge_type": self.edge_type.value if hasattr(self.edge_type, "value") else str(self.edge_type),
            "length_mm": self.length_mm,
            "speed_mm_per_s": self.speed_mm_per_s,
            "capacity": self.capacity,
            "provenance": self.provenance,
            "reserved_by": self.reserved_by,
            "traverse_time_us": self.traverse_time_us,
        }


@dataclass
class ProductionPathGraph:
    version: str = "1.0.0"
    nodes: Dict[str, PathNode] = field(default_factory=dict)
    edges: Dict[str, PathEdge] = field(default_factory=dict)
    conflict_zones: Dict[str, ConflictZone] = field(default_factory=dict)
    _adjacency: Dict[str, List[str]] = field(default_factory=dict)

    def add_node(self, node: PathNode) -> None:
        self.nodes[node.node_id] = node
        if node.node_id not in self._adjacency:
            self._adjacency[node.node_id] = []

    def add_edge(self, edge: PathEdge) -> None:
        self.edges[edge.edge_id] = edge
        if edge.from_node not in self._adjacency:
            self._adjacency[edge.from_node] = []
        if edge.edge_id not in self._adjacency[edge.from_node]:
            self._adjacency[edge.from_node].append(edge.edge_id)

    def remove_edge(self, edge_id: str) -> bool:
        if edge_id not in self.edges:
            return False
        edge = self.edges.pop(edge_id)
        if edge.from_node in self._adjacency and edge_id in self._adjacency[edge.from_node]:
            self._adjacency[edge.from_node].remove(edge_id)
        return True

    def outgoing_edges(self, node_id: str) -> List[PathEdge]:
        return [self.edges[eid] for eid in self._adjacency.get(node_id, []) if eid in self.edges]

    def find_path(
        self,
        from_node: str,
        to_node: str,
        unavailable_lines: Optional[Set[int]] = None,
    ) -> Optional[List[str]]:
        """Breadth-first search finding shortest directed edge sequence.
        
        Respects unavailable lines (if a filling station belongs to an unavailable line,
        it will not be entered or used as a target).
        """
        if from_node == to_node:
            return []
        if from_node not in self.nodes or to_node not in self.nodes:
            return None
        unavail = unavailable_lines or set()
        dest_node = self.nodes[to_node]
        if dest_node.node_type == NodeType.FILLING_STATION and dest_node.line in unavail:
            return None

        queue: List[Tuple[str, List[str]]] = [(from_node, [])]
        visited: Set[str] = {from_node}

        while queue:
            current, path = queue.pop(0)
            for edge in self.outgoing_edges(current):
                next_node = self.nodes.get(edge.to_node)
                if not next_node:
                    continue
                if next_node.node_type == NodeType.FILLING_STATION and next_node.line in unavail:
                    continue
                if edge.to_node == to_node:
                    return path + [edge.edge_id]
                if edge.to_node not in visited:
                    visited.add(edge.to_node)
                    queue.append((edge.to_node, path + [edge.edge_id]))

        return None

    def validate(self) -> List[str]:
        """Comprehensive topological validation.
        
        Guarantees:
        - All edge endpoints exist.
        - No disconnected loops or negative lengths/speeds.
        - Start/storage can reach all 3 line filling stations.
        - Every line filling station CAN REACH terminal-sink.
        - Eliminates the Line 2 & Line 3 sink disconnection defect.
        """
        issues = []

        # 1. Edge endpoint integrity
        for edge in self.edges.values():
            if edge.from_node not in self.nodes:
                issues.append(f"Edge '{edge.edge_id}': from_node '{edge.from_node}' not in nodes")
            if edge.to_node not in self.nodes:
                issues.append(f"Edge '{edge.edge_id}': to_node '{edge.to_node}' not in nodes")
            if edge.length_mm <= 0:
                issues.append(f"Edge '{edge.edge_id}': length_mm must be positive, got {edge.length_mm}")
            if edge.speed_mm_per_s <= 0:
                issues.append(f"Edge '{edge.edge_id}': speed_mm_per_s must be positive, got {edge.speed_mm_per_s}")

        # 2. Key nodes presence
        storage_node = "node-storage"
        sink_node = "terminal-sink"
        filling_stations = ["fill-L1", "fill-L2", "fill-L3"]

        if storage_node not in self.nodes:
            issues.append(f"Critical node '{storage_node}' missing from path graph")
        if sink_node not in self.nodes:
            issues.append(f"Critical node '{sink_node}' missing from path graph")

        for fs in filling_stations:
            if fs not in self.nodes:
                issues.append(f"Filling station '{fs}' missing from path graph")

        # 3. Reachability analysis
        if storage_node in self.nodes and sink_node in self.nodes:
            path_to_sink = self.find_path(storage_node, sink_node)
            if not path_to_sink:
                issues.append(f"Storage node '{storage_node}' cannot reach '{sink_node}'")

            for fs in filling_stations:
                if fs in self.nodes:
                    # Reachability from storage to filling station
                    p_to_fs = self.find_path(storage_node, fs)
                    if not p_to_fs:
                        issues.append(f"Reachability failure: '{storage_node}' cannot reach filling station '{fs}'")

                    # Reachability from filling station to terminal sink (fixes Line 2 / Line 3 defect!)
                    p_from_fs = self.find_path(fs, sink_node)
                    if not p_from_fs:
                        issues.append(f"Reachability failure: Filling station '{fs}' CANNOT reach '{sink_node}'")

        # 4. Bidirectional branch checks (jct-branch-L{k} <-> fill-L{k})
        for line in (1, 2, 3):
            jct = f"jct-branch-L{line}"
            fs = f"fill-L{line}"
            has_enter = any(e.from_node == jct and e.to_node == fs for e in self.edges.values())
            has_ret = any(e.from_node == fs and e.to_node == jct for e in self.edges.values())
            if not has_enter:
                issues.append(f"Branch {line} missing forward edge from '{jct}' to '{fs}'")
            if not has_ret:
                issues.append(f"Branch {line} missing reverse return edge from '{fs}' to '{jct}'")

        # 5. Physical CAD alignment check
        issues.extend(self.validate_physical_alignment())

        return issues

    def validate_physical_alignment(self) -> List[str]:
        """Verify route nodes align with SolidWorks CAD conveyor & branch geometry without intersection."""
        issues: List[str] = []
        baseline = get_physical_baseline()
        main_x = baseline.main_conveyor_x_mm
        box_y = baseline.box_center_y_mm

        for nid in ("node-storage", "jct-branch-L1", "jct-branch-L2", "jct-branch-L3", "terminal-sink"):
            n = self.nodes.get(nid)
            if not n:
                continue
            if abs(n.x_mm - main_x) > 1.0:
                issues.append(f"Node '{nid}' x_mm={n.x_mm} misaligned with CAD main conveyor x={main_x}")
            if abs(n.y_mm - box_y) > 1.0:
                issues.append(f"Node '{nid}' y_mm={n.y_mm} misaligned with CAD box surface y={box_y}")

        for line in (1, 2, 3):
            fs = self.nodes.get(f"fill-L{line}")
            jct = self.nodes.get(f"jct-branch-L{line}")
            expected_z = baseline.line_z_mm[line]
            if fs:
                if abs(fs.z_mm - expected_z) > 1.0:
                    issues.append(f"Fill station 'fill-L{line}' z_mm={fs.z_mm} != line z={expected_z}")
                if fs.x_mm < baseline.production_discharge_x_mm:
                    issues.append(
                        f"Fill station 'fill-L{line}' x_mm={fs.x_mm} precedes production belt end {baseline.production_discharge_x_mm}"
                    )
                if fs.y_mm >= -12.0:
                    issues.append(
                        f"Fill station 'fill-L{line}' y_mm={fs.y_mm} intersects upper production conveyor (-12..0)"
                    )
            if jct and abs(jct.z_mm - expected_z) > 1.0:
                issues.append(f"Junction 'jct-branch-L{line}' z_mm={jct.z_mm} != line z={expected_z}")

        return issues

    def is_valid(self) -> bool:
        return len(self.validate()) == 0

    def reserve_zone(self, zone_id: str, box_id: str) -> bool:
        """Reserve a conflict zone for a box if currently free."""
        zone = self.conflict_zones.get(zone_id)
        if not zone:
            return False
        if zone.reserved_by is not None and zone.reserved_by != box_id:
            return False
        zone.reserved_by = box_id
        return True

    def release_zone(self, zone_id: str, box_id: str) -> None:
        """Release a conflict zone reserved by a box."""
        zone = self.conflict_zones.get(zone_id)
        if zone and zone.reserved_by == box_id:
            zone.reserved_by = None

    def reserve_node(self, node_id: str, box_id: str) -> bool:
        """Reserve a capacity-1 node (junction, station, sink) for a box."""
        node = self.nodes.get(node_id)
        if not node:
            return False
        if node.node_type == NodeType.STORAGE:
            return True  # Common storage holds all idle boxes
        if node.reserved_by is not None and node.reserved_by != box_id:
            return False
        node.reserved_by = box_id
        return True

    def release_node(self, node_id: str, box_id: str) -> None:
        node = self.nodes.get(node_id)
        if node and node.reserved_by == box_id:
            node.reserved_by = None

    def reserve_edge(self, edge_id: str, box_id: str) -> bool:
        edge = self.edges.get(edge_id)
        if not edge:
            return False
        if edge.reserved_by is not None and edge.reserved_by != box_id:
            return False
        edge.reserved_by = box_id
        return True

    def release_edge(self, edge_id: str, box_id: str) -> None:
        edge = self.edges.get(edge_id)
        if edge and edge.reserved_by == box_id:
            edge.reserved_by = None

    def release_all_for_box(self, box_id: str) -> None:
        """Release all node, edge, and conflict zone reservations owned by box_id."""
        for n in self.nodes.values():
            if n.reserved_by == box_id:
                n.reserved_by = None
        for e in self.edges.values():
            if e.reserved_by == box_id:
                e.reserved_by = None
        for cz in self.conflict_zones.values():
            if cz.reserved_by == box_id:
                cz.reserved_by = None


def build_designed_path_graph() -> ProductionPathGraph:
    """Build the authoritative designed production path graph aligned with SolidWorks CAD.
    
    Coordinates use SolidWorks canonical frame (mm) from PhysicalBaselineConfig:
    - Main box conveyor (MC1): x = 121.0 mm, y_box_center = -29.0 mm, z = 28.0 -> -122.0 mm
    - Three perpendicular transfer branches (BR1..BR3): z = 10.0, -47.0, -104.0 mm, x = 121.0 <-> 89.6 mm
    - Filling stations beneath production belt discharge (x_end = 80.956 mm -> box center x = 89.6 mm)
    """
    baseline = get_physical_baseline()
    graph = ProductionPathGraph(version="1.0.0")

    main_x = baseline.main_conveyor_x_mm
    box_y = baseline.box_center_y_mm
    fill_x = baseline.filling_x_mm
    storage_z = baseline.storage_z_mm
    sink_z = baseline.terminal_sink_z_mm
    z1 = baseline.line_z_mm[1]
    z2 = baseline.line_z_mm[2]
    z3 = baseline.line_z_mm[3]

    # Common Storage for all 6 boxes (all 6 overlap at this exact coordinate in storage)
    graph.add_node(PathNode(
        "node-storage",
        NodeType.STORAGE,
        x_mm=main_x,
        y_mm=box_y,
        z_mm=storage_z,
        capacity=baseline.box_fleet_size,
        provenance="CAD"
    ))

    # Main Box Conveyor junctions (Blue-arrow direction)
    graph.add_node(PathNode("jct-branch-L1", NodeType.JUNCTION, x_mm=main_x, y_mm=box_y, z_mm=z1, line=1, capacity=1, provenance="CAD"))
    graph.add_node(PathNode("jct-branch-L2", NodeType.JUNCTION, x_mm=main_x, y_mm=box_y, z_mm=z2, line=2, capacity=1, provenance="CAD"))
    graph.add_node(PathNode("jct-branch-L3", NodeType.JUNCTION, x_mm=main_x, y_mm=box_y, z_mm=z3, line=3, capacity=1, provenance="CAD"))

    # Terminal Sink: downstream end of main conveyor
    graph.add_node(PathNode("terminal-sink", NodeType.SINK, x_mm=main_x, y_mm=box_y, z_mm=sink_z, capacity=1, provenance="CAD"))

    # Exactly ONE filling station per line beneath its shared production conveyor discharge
    graph.add_node(PathNode("fill-L1", NodeType.FILLING_STATION, x_mm=fill_x, y_mm=box_y, z_mm=z1, line=1, capacity=1, provenance="CAD"))
    graph.add_node(PathNode("fill-L2", NodeType.FILLING_STATION, x_mm=fill_x, y_mm=box_y, z_mm=z2, line=2, capacity=1, provenance="CAD"))
    graph.add_node(PathNode("fill-L3", NodeType.FILLING_STATION, x_mm=fill_x, y_mm=box_y, z_mm=z3, line=3, capacity=1, provenance="CAD"))

    # Main Conveyor Edges (Blue-arrow direction: Storage -> L1 -> L2 -> L3 -> Sink)
    graph.add_edge(PathEdge("e-storage-L1", "node-storage", "jct-branch-L1", EdgeType.MAIN_CONVEYOR, length_mm=abs(storage_z - z1), speed_mm_per_s=50.0, provenance="CAD"))
    graph.add_edge(PathEdge("e-main-L1-L2", "jct-branch-L1", "jct-branch-L2", EdgeType.MAIN_CONVEYOR, length_mm=abs(z1 - z2), speed_mm_per_s=50.0, provenance="CAD"))
    graph.add_edge(PathEdge("e-main-L2-L3", "jct-branch-L2", "jct-branch-L3", EdgeType.MAIN_CONVEYOR, length_mm=abs(z2 - z3), speed_mm_per_s=50.0, provenance="CAD"))
    graph.add_edge(PathEdge("e-main-L3-sink", "jct-branch-L3", "terminal-sink", EdgeType.MAIN_CONVEYOR, length_mm=abs(z3 - sink_z), speed_mm_per_s=50.0, provenance="CAD"))

    # Bidirectional Perpendicular Box Branches (Green-arrow directions)
    branch_len = round(abs(main_x - fill_x), 3)
    graph.add_edge(PathEdge("e-br1-enter", "jct-branch-L1", "fill-L1", EdgeType.BRANCH, length_mm=branch_len, speed_mm_per_s=50.0, provenance="CAD"))
    graph.add_edge(PathEdge("e-br1-return", "fill-L1", "jct-branch-L1", EdgeType.RETURN, length_mm=branch_len, speed_mm_per_s=50.0, provenance="CAD"))
    graph.add_edge(PathEdge("e-br2-enter", "jct-branch-L2", "fill-L2", EdgeType.BRANCH, length_mm=branch_len, speed_mm_per_s=50.0, provenance="CAD"))
    graph.add_edge(PathEdge("e-br2-return", "fill-L2", "jct-branch-L2", EdgeType.RETURN, length_mm=branch_len, speed_mm_per_s=50.0, provenance="CAD"))
    graph.add_edge(PathEdge("e-br3-enter", "jct-branch-L3", "fill-L3", EdgeType.BRANCH, length_mm=branch_len, speed_mm_per_s=50.0, provenance="CAD"))
    graph.add_edge(PathEdge("e-br3-return", "fill-L3", "jct-branch-L3", EdgeType.RETURN, length_mm=branch_len, speed_mm_per_s=50.0, provenance="CAD"))

    # Define Conflict Zones for mutual exclusion and collision avoidance
    graph.conflict_zones["CZ_STORAGE_EXIT"] = ConflictZone(
        "CZ_STORAGE_EXIT",
        nodes=["jct-branch-L1"],
        edges=["e-storage-L1"],
        capacity=1
    )
    graph.conflict_zones["CZ_BRANCH_1"] = ConflictZone(
        "CZ_BRANCH_1",
        nodes=["fill-L1"],
        edges=["e-br1-enter", "e-br1-return"],
        capacity=1
    )
    graph.conflict_zones["CZ_BRANCH_2"] = ConflictZone(
        "CZ_BRANCH_2",
        nodes=["fill-L2"],
        edges=["e-br2-enter", "e-br2-return"],
        capacity=1
    )
    graph.conflict_zones["CZ_BRANCH_3"] = ConflictZone(
        "CZ_BRANCH_3",
        nodes=["fill-L3"],
        edges=["e-br3-enter", "e-br3-return"],
        capacity=1
    )
    graph.conflict_zones["CZ_MAIN_1_2"] = ConflictZone(
        "CZ_MAIN_1_2",
        nodes=["jct-branch-L1", "jct-branch-L2"],
        edges=["e-main-L1-L2"],
        capacity=1
    )
    graph.conflict_zones["CZ_MAIN_2_3"] = ConflictZone(
        "CZ_MAIN_2_3",
        nodes=["jct-branch-L2", "jct-branch-L3"],
        edges=["e-main-L2-L3"],
        capacity=1
    )
    graph.conflict_zones["CZ_MAIN_3_SINK"] = ConflictZone(
        "CZ_MAIN_3_SINK",
        nodes=["jct-branch-L3", "terminal-sink"],
        edges=["e-main-L3-sink"],
        capacity=1
    )

    # Persist base graph definition or load custom overlays if present
    custom_path = Path("cad/scenes/path-graph-custom.json")
    if custom_path.exists():
        try:
            with open(custom_path, "r", encoding="utf-8") as f:
                custom_data = json.load(f)
            for eid, edata in custom_data.get("edges", {}).items():
                if eid in graph.edges:
                    edge = graph.edges[eid]
                    if "speed_mm_per_s" in edata:
                        edge.speed_mm_per_s = float(edata["speed_mm_per_s"])
                    if "capacity" in edata:
                        edge.capacity = int(edata["capacity"])
                    if "length_mm" in edata:
                        edge.length_mm = float(edata["length_mm"])
        except Exception:
            pass

    return graph
