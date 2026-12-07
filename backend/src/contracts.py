"""Authoritative shared data and event contracts for AutoPack.

Schema version: 1.0.0
All timestamps are UTC milliseconds or ISO8601 UTC strings.
Provenance tags:
- 'simulated'
- 'observed'
- 'estimated'
- 'actual_simulated_ground_truth'
- 'counterfactual'
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


# ---------------------------------------------------------
# 1. Provenance & Schema Version
# ---------------------------------------------------------
SCHEMA_VERSION = "1.0.0"

class Provenance(str, Enum):
    SIMULATED = "simulated"
    OBSERVED = "observed"
    ESTIMATED = "estimated"
    GROUND_TRUTH = "actual_simulated_ground_truth"
    COUNTERFACTUAL = "counterfactual"


# ---------------------------------------------------------
# 2. Lifecycle & Roles
# ---------------------------------------------------------
class SystemLifecycleState(str, Enum):
    STOPPED = "STOPPED"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    PAUSING = "PAUSING"
    PAUSED = "PAUSED"
    STOPPING = "STOPPING"
    ERROR = "ERROR"

class UserRole(str, Enum):
    ADMIN = "admin"
    OPERATOR = "operator"
    EVALUATOR = "evaluator"
    CUSTOMER = "customer"

class AuthUser(BaseModel):
    uid: str
    email: Optional[str] = None
    role: UserRole
    display_name: Optional[str] = None
    created_at: int = Field(description="Epoch ms")


# ---------------------------------------------------------
# 3. Catalogue & Orders
# ---------------------------------------------------------
class ProductSku(str, Enum):
    P1 = "P1"
    P2 = "P2"
    P3 = "P3"
    P4 = "P4"

class Product(BaseModel):
    id: ProductSku
    name: str
    description: str
    price_paise: int
    color: str
    material: str = "transparent_glass"
    max_order_qty: int = 20

class OrderItem(BaseModel):
    product_id: ProductSku
    quantity: int = Field(ge=1, le=20)
    unit_price_paise: int

class CustomerOrderStatus(str, Enum):
    ORDER_PLACED = "Order Placed"
    ACCEPTED = "Accepted"
    IN_PRODUCTION = "In Production"
    COMPLETED = "Completed"

class InternalOrderState(str, Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    BATCHED = "BATCHED"
    SCHEDULED = "SCHEDULED"
    IN_PRODUCTION = "IN_PRODUCTION"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"

class OrderType(str, Enum):
    STANDARD = "standard"
    RUSH = "rush"

class Order(BaseModel):
    id: str
    idempotency_key: str
    customer_id: str
    firebase_uid: str
    guest_display_id: Optional[str] = None
    order_type: OrderType = OrderType.STANDARD
    state: InternalOrderState = InternalOrderState.PENDING
    customer_status: CustomerOrderStatus = CustomerOrderStatus.ORDER_PLACED
    items: Dict[ProductSku, int]
    total_qty: int
    base_price_paise: int
    surcharge_paise: int = 0
    total_paise: int
    batch_id: Optional[str] = None
    box_id: Optional[str] = None
    created_at: int
    updated_at: int
    estimated_completion_at: Optional[int] = None
    completed_at: Optional[int] = None


# ---------------------------------------------------------
# 4. Batch Collector
# ---------------------------------------------------------
class BatchStatus(str, Enum):
    COLLECTING = "COLLECTING"
    FROZEN = "FROZEN"
    PLANNING = "PLANNING"
    SCHEDULED = "SCHEDULED"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"

class OrderBatch(BaseModel):
    id: str
    window_start_ms: int
    window_end_ms: int
    order_ids: List[str]
    total_orders: int
    total_balls: int
    status: BatchStatus = BatchStatus.COLLECTING
    winning_plan_id: Optional[str] = None
    created_at: int
    frozen_at: Optional[int] = None


# ---------------------------------------------------------
# 5. Asset Groups & Virtual Sensors (19 Monitored Groups)
# ---------------------------------------------------------
class AssetGroupType(str, Enum):
    HOPPER_CHUTE_DISPENSER = "hopper_chute_dispenser"
    PRODUCTION_CONVEYOR = "production_conveyor"
    MAIN_CONVEYOR = "main_conveyor"
    TRANSFER_BRANCH = "transfer_branch"

class MachineAsset(BaseModel):
    id: str
    name: str
    asset_type: AssetGroupType
    line_number: Optional[int] = None
    position_index: Optional[int] = None
    is_motorized: bool = True
    health_score: float = Field(default=100.0, ge=0.0, le=100.0)
    temperature_c: float = 25.0
    vibration_mms: float = 0.0
    current_amps: float = 0.0
    is_operational: bool = True
    last_updated: int

class SensorObservation(BaseModel):
    asset_id: str
    timestamp_ms: int
    provenance: Provenance = Provenance.OBSERVED
    temperature_c: float
    vibration_mms: float
    current_amps: float
    speed_mps: Optional[float] = None
    level_units: Optional[int] = None
    optical_count: Optional[int] = None
    jam_detected: bool = False


# ---------------------------------------------------------
# 6. Boxes & Routing
# ---------------------------------------------------------
class BoxState(str, Enum):
    STORAGE = "STORAGE"
    DISPATCHED = "DISPATCHED"
    TRANSFERRING = "TRANSFERRING"
    FILLING = "FILLING"
    RETURNING = "RETURNING"
    UNLOADING_SINK = "UNLOADING_SINK"

class Box(BaseModel):
    id: str  # BOX-01 to BOX-06
    state: BoxState = BoxState.STORAGE
    current_order_id: Optional[str] = None
    current_batch_id: Optional[str] = None
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    rotation_deg: float = 0.0
    current_node: str = "NODE_STORAGE"
    target_node: Optional[str] = None
    contents: Dict[ProductSku, int] = Field(default_factory=dict)
    fill_count: int = 0
    max_capacity: int = 80


# ---------------------------------------------------------
# 7. Agent Plans & Decisions
# ---------------------------------------------------------
class AgentType(str, Enum):
    RULE_BASED = "Rule-Based Agent"
    RL = "RL Agent"
    MAIN = "Main Agent"

class CandidatePlan(BaseModel):
    plan_id: str
    batch_id: str
    agent_type: AgentType
    plan_signature: str
    box_assignments: Dict[str, str]  # order_id -> box_id
    line_sequences: Dict[str, List[int]]  # box_id -> [1, 2, etc.]
    predicted_makespan_s: float
    health_impact_score: float = Field(ge=0.0, le=100.0)
    performance_score: float = Field(ge=0.0, le=100.0)
    final_score: float = Field(ge=0.0, le=100.0)
    is_safe: bool = True
    is_blocked: bool = False
    created_at: int

class PlanDecision(BaseModel):
    decision_id: str
    batch_id: str
    winning_plan_id: str
    winning_agent: AgentType
    rule_plan_score: float
    rl_plan_score: float
    reason: str
    decided_at: int


# ---------------------------------------------------------
# 8. Alarms & Protective Actions
# ---------------------------------------------------------
class AlarmSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"

class Alarm(BaseModel):
    id: str
    asset_id: str
    severity: AlarmSeverity
    title: str
    message: str
    beep_audio_required: bool = False
    is_active: bool = True
    triggered_at: int
    acknowledged_at: Optional[int] = None
    resolved_at: Optional[int] = None
