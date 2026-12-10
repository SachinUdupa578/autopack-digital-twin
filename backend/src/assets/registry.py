"""Authoritative 19 Monitored Asset Groups & CAD Component Mapping.

Maps each of the 19 required stable asset group IDs to:
- Asset class (hopper_chute_dispenser, production_conveyor, main_conveyor, transfer_branch)
- Line number & product SKU (where applicable)
- Real SolidWorks CAD component IDs & mesh indices from cad/cad_mapping.json
- Drive/motor subcomponent IDs for motorized sensor channels (vibration, temperature, current)
- Passive vs active subcomponent channel bindings (passive hopper/chute walls do NOT have motor current)
- Legacy alias resolution (H1_1, PC1, MC1, BR1, hopper-L1-P1, line_1, etc.)
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


CANONICAL_ASSET_IDS: Tuple[str, ...] = (
    "L1_P1_FEED", "L1_P2_FEED", "L1_P3_FEED", "L1_P4_FEED", "L1_PRODUCT_CONVEYOR",
    "L2_P1_FEED", "L2_P2_FEED", "L2_P3_FEED", "L2_P4_FEED", "L2_PRODUCT_CONVEYOR",
    "L3_P1_FEED", "L3_P2_FEED", "L3_P3_FEED", "L3_P4_FEED", "L3_PRODUCT_CONVEYOR",
    "MAIN_BOX_CONVEYOR",
    "L1_BOX_BRANCH", "L2_BOX_BRANCH", "L3_BOX_BRANCH",
)


@dataclass(frozen=True)
class AssetGroupDefinition:
    asset_id: str
    name: str
    asset_type: str  # hopper_chute_dispenser | production_conveyor | main_conveyor | transfer_branch
    line_number: Optional[int]
    position_index: Optional[int]
    product_sku: Optional[str]
    is_motorized: bool
    drive_subcomponent: str
    hopper_id: Optional[str]
    cad_component_ids: Tuple[str, ...]
    cad_mesh_indices: Tuple[int, ...]
    sensor_component_bindings: Dict[str, str] = field(default_factory=dict)
    legacy_aliases: Tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "asset_id": self.asset_id,
            "name": self.name,
            "asset_type": self.asset_type,
            "line_number": self.line_number,
            "position_index": self.position_index,
            "product_sku": self.product_sku,
            "is_motorized": self.is_motorized,
            "drive_subcomponent": self.drive_subcomponent,
            "hopper_id": self.hopper_id,
            "cad_component_ids": list(self.cad_component_ids),
            "cad_mesh_indices": list(self.cad_mesh_indices),
            "sensor_component_bindings": dict(self.sensor_component_bindings),
            "legacy_aliases": list(self.legacy_aliases),
        }


def _load_cad_mapping() -> dict:
    here = Path(__file__).resolve()
    for p in here.parents:
        candidate = p / "cad" / "cad_mapping.json"
        if candidate.exists():
            try:
                return json.loads(candidate.read_text(encoding="utf-8"))
            except Exception:
                return {}
    return {}


def _build_registry() -> Dict[str, AssetGroupDefinition]:
    mapping = _load_cad_mapping()
    components = mapping.get("components", [])
    primary_hoppers = {
        (int(h["line"]), int(h["position"])): h
        for h in mapping.get("primary_hoppers", [])
        if "line" in h and "position" in h
    }

    hopper_x_by_pos = {1: -60.0, 2: -20.0, 3: 20.0, 4: 60.0}
    line_z_by_num = {1: 10.0, 2: -47.0, 3: -104.0}

    def _find_components(line: Optional[int], roles: Tuple[str, ...], x_target: Optional[float] = None,
                         y_range: Optional[Tuple[float, float]] = None,
                         x_range: Optional[Tuple[float, float]] = None) -> Tuple[List[str], List[int]]:
        cids: List[str] = []
        midxs: List[int] = []
        for c in components:
            if c.get("proposed_role") not in roles:
                continue
            if line is not None and c.get("proposed_line") != line:
                continue
            tr = c.get("transform", {}).get("translation_mm", [0.0, 0.0, 0.0])
            tx, ty = float(tr[0]), float(tr[1])
            if x_target is not None and abs(tx - x_target) > 5.0:
                continue
            if y_range is not None and not (y_range[0] <= ty <= y_range[1]):
                continue
            if x_range is not None and not (x_range[0] <= tx <= x_range[1]):
                continue
            cids.append(str(c.get("component_id")))
            midxs.append(int(c.get("mesh_index", 0)))
        return cids, midxs

    registry: Dict[str, AssetGroupDefinition] = {}

    # 1..12: Feed units (hopper + own chute + own dispenser) on Lines 1-3, P1-P4
    for line in (1, 2, 3):
        for pos in (1, 2, 3, 4):
            sku = f"P{pos}"
            asset_id = f"L{line}_{sku}_FEED"
            x_target = hopper_x_by_pos[pos]
            ph = primary_hoppers.get((line, pos))
            hopper_cid = ph["component_id"] if ph else f"storage-L{line}-P{pos}"

            disp_cids, disp_idxs = _find_components(
                line, ("hopper", "dispenser", "dispenser_shaft", "dispenser_housing", "chute"), x_target=x_target
            )
            # Pick the primary dispenser / shaft as drive subcomponent
            drive_cid = next((cid for cid in disp_cids if cid.startswith("dispenser-") and "shaft" not in cid and "housing" not in cid), f"dispenser-L{line}-{sku}")
            chute_cid = next((cid for cid in disp_cids if cid.startswith("chute-")), f"chute-L{line}-{sku}")

            all_cids = [hopper_cid] + [cid for cid in disp_cids if cid != hopper_cid]
            all_idxs = list(disp_idxs)
            for c in components:
                if c.get("component_id") == hopper_cid:
                    idx = int(c.get("mesh_index", 0))
                    if idx not in all_idxs:
                        all_idxs.insert(0, idx)
                    break

            registry[asset_id] = AssetGroupDefinition(
                asset_id=asset_id,
                name=f"Line {line} {sku} Feed (Hopper + Chute + Dispenser)",
                asset_type="hopper_chute_dispenser",
                line_number=line,
                position_index=pos,
                product_sku=sku,
                is_motorized=True,
                drive_subcomponent=drive_cid,
                hopper_id=f"hopper-L{line}-{sku}",
                cad_component_ids=tuple(all_cids),
                cad_mesh_indices=tuple(all_idxs),
                sensor_component_bindings={
                    "vibration_mms": drive_cid,
                    "temperature_c": drive_cid,
                    "current_amps": drive_cid,
                    "dispenser_state": drive_cid,
                    "dispenser_rate": drive_cid,
                    "hopper_level": hopper_cid,
                    "hopper_fill_pct": hopper_cid,
                    "optical_ball_count": chute_cid,
                    "jam_detected": chute_cid,
                },
                legacy_aliases=(
                    f"H{line}_{pos}",
                    f"hopper-L{line}-{sku}",
                    f"dispenser_L{line}_{sku}",
                ),
            )

        # 5, 10, 15: Shared Production Conveyor on Line 1, 2, 3 (y around -6)
        pc_id = f"L{line}_PRODUCT_CONVEYOR"
        pc_cids, pc_idxs = _find_components(
            line, ("conveyor", "roller", "roller_shaft", "roller_housing"),
            y_range=(-15.0, 5.0),
            x_range=(-90.0, 90.0),
        )
        belt_cid = next((cid for cid in pc_cids if cid.startswith("conveyer-belt-")), f"conveyer-belt-PC{line}")
        drive_roller = next((cid for cid in pc_cids if cid.startswith("roller-for-belt-")), belt_cid)

        registry[pc_id] = AssetGroupDefinition(
            asset_id=pc_id,
            name=f"Line {line} Shared Production Conveyor",
            asset_type="production_conveyor",
            line_number=line,
            position_index=None,
            product_sku=None,
            is_motorized=True,
            drive_subcomponent=drive_roller,
            hopper_id=None,
            cad_component_ids=tuple(pc_cids or [belt_cid]),
            cad_mesh_indices=tuple(pc_idxs),
            sensor_component_bindings={
                "vibration_mms": drive_roller,
                "temperature_c": drive_roller,
                "current_amps": drive_roller,
                "conveyor_speed": belt_cid,
                "conveyor_position": belt_cid,
                "optical_ball_count": belt_cid,
                "jam_detected": belt_cid,
            },
            legacy_aliases=(
                f"PC{line}",
                f"conveyor_L{line}",
                f"line_{line}",
                f"line-{line}",
            ),
        )

    # 16: Main Box Conveyor (x ~ 121, y ~ -39)
    mc_cids, mc_idxs = _find_components(
        None, ("conveyor", "roller", "roller_shaft", "roller_housing"),
        y_range=(-48.0, -30.0),
        x_range=(105.0, 140.0),
    )
    mc_belt = next((cid for cid in mc_cids if cid.startswith("conveyer-belt-")), "conveyer-belt-29")
    mc_drive = next((cid for cid in mc_cids if cid.startswith("roller-for-belt-")), mc_belt)

    registry["MAIN_BOX_CONVEYOR"] = AssetGroupDefinition(
        asset_id="MAIN_BOX_CONVEYOR",
        name="Main Box Conveyor (Shared)",
        asset_type="main_conveyor",
        line_number=None,
        position_index=None,
        product_sku=None,
        is_motorized=True,
        drive_subcomponent=mc_drive,
        hopper_id=None,
        cad_component_ids=tuple(mc_cids or [mc_belt]),
        cad_mesh_indices=tuple(mc_idxs),
        sensor_component_bindings={
            "vibration_mms": mc_drive,
            "temperature_c": mc_drive,
            "current_amps": mc_drive,
            "conveyor_speed": mc_belt,
            "conveyor_position": mc_belt,
            "box_presence": mc_belt,
            "jam_detected": mc_belt,
        },
        legacy_aliases=("MC1", "main_conveyor", "conveyor"),
    )

    # 17..19: Perpendicular Bidirectional Box Transfer Branches (BR1, BR2, BR3 at y ~ -39, x ~ 75)
    for line in (1, 2, 3):
        br_id = f"L{line}_BOX_BRANCH"
        br_cids, br_idxs = _find_components(
            line, ("conveyor", "roller", "roller_shaft", "roller_housing"),
            y_range=(-48.0, -30.0),
            x_range=(-20.0, 165.0),
        )
        # Also include the main belt mesh at x=75.342 for that line if its x_range overlaps
        for c in components:
            if c.get("proposed_role") == "conveyor" and c.get("proposed_line") == line:
                tr = c.get("transform", {}).get("translation_mm", [0, 0, 0])
                if float(tr[1]) < -30.0 and abs(float(tr[0]) - 75.342) < 15.0:
                    cid = str(c.get("component_id"))
                    if cid not in br_cids:
                        br_cids.insert(0, cid)
                        br_idxs.insert(0, int(c.get("mesh_index", 0)))

        br_belt = next((cid for cid in br_cids if cid.startswith("conveyer-belt-")), f"conveyer-belt-BR{line}")
        br_drive = next((cid for cid in br_cids if cid.startswith("roller-for-belt-")), br_belt)

        registry[br_id] = AssetGroupDefinition(
            asset_id=br_id,
            name=f"Line {line} Box Transfer Branch (Bidirectional)",
            asset_type="transfer_branch",
            line_number=line,
            position_index=None,
            product_sku=None,
            is_motorized=True,
            drive_subcomponent=br_drive,
            hopper_id=None,
            cad_component_ids=tuple(br_cids or [br_belt]),
            cad_mesh_indices=tuple(br_idxs),
            sensor_component_bindings={
                "vibration_mms": br_drive,
                "temperature_c": br_drive,
                "current_amps": br_drive,
                "conveyor_speed": br_belt,
                "branch_occupancy": br_belt,
                "box_presence": br_belt,
                "box_position_mm": br_belt,
                "jam_detected": br_belt,
            },
            legacy_aliases=(f"BR{line}", f"branch_L{line}"),
        )

    assert len(registry) == 19, f"Expected 19 canonical assets, built {len(registry)}"
    return registry


_REGISTRY: Optional[Dict[str, AssetGroupDefinition]] = None
_ALIAS_INDEX: Optional[Dict[str, str]] = None


def get_asset_registry() -> Dict[str, AssetGroupDefinition]:
    global _REGISTRY, _ALIAS_INDEX
    if _REGISTRY is None:
        _REGISTRY = _build_registry()
        _ALIAS_INDEX = {}
        for aid, defn in _REGISTRY.items():
            _ALIAS_INDEX[aid] = aid
            _ALIAS_INDEX[aid.lower()] = aid
            for alias in defn.legacy_aliases:
                _ALIAS_INDEX[alias] = aid
                _ALIAS_INDEX[alias.lower()] = aid
    return _REGISTRY


def resolve_asset_id(raw_id: str) -> Optional[str]:
    get_asset_registry()
    assert _ALIAS_INDEX is not None
    return _ALIAS_INDEX.get(raw_id) or _ALIAS_INDEX.get(raw_id.lower())


def get_asset_definition(asset_id: str) -> Optional[AssetGroupDefinition]:
    reg = get_asset_registry()
    canonical = resolve_asset_id(asset_id)
    return reg.get(canonical) if canonical else None


def list_asset_definitions() -> List[AssetGroupDefinition]:
    reg = get_asset_registry()
    return [reg[aid] for aid in CANONICAL_ASSET_IDS]
