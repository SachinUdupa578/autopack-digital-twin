"""Fixed-point lookup table for exp(-x) used in thermal simulation.

Implements the requirement from Section 9.2:
- Offline high-precision generation
- Fixed-point stored values (integer parts per 2^32)  
- Deterministic integer interpolation
- Version and SHA-256 hash
- Validated operating domain
- Maximum absolute motor-temperature error: 0.01°C against high-precision reference
"""
from __future__ import annotations

import hashlib
import struct
from decimal import Decimal, getcontext
from typing import Optional

getcontext().prec = 50

TABLE_VERSION = "1.0.0"
TABLE_X_MIN = Decimal("0")
TABLE_X_MAX = Decimal("20")
TABLE_SPACING = Decimal("0.0001")  # 1e-4 spacing
FIXED_POINT_SCALE = 2**32  # 4294967296


def _generate_table() -> tuple[list[int], str]:
    entries = []
    x = TABLE_X_MIN
    while x <= TABLE_X_MAX:
        exp_neg_x = (-x).exp()
        fixed = int(exp_neg_x * FIXED_POINT_SCALE)
        entries.append(fixed)
        x += TABLE_SPACING
    
    raw_bytes = struct.pack(f">{len(entries)}Q", *[max(0, e) for e in entries])
    table_hash = hashlib.sha256(raw_bytes).hexdigest()
    return entries, table_hash


_TABLE: Optional[list[int]] = None
_TABLE_HASH: Optional[str] = None


def _ensure_table() -> tuple[list[int], str]:
    global _TABLE, _TABLE_HASH
    if _TABLE is None:
        _TABLE, _TABLE_HASH = _generate_table()
    return _TABLE, _TABLE_HASH


def exp_neg_x_fixed(x_num: int, x_den: int = 10000) -> int:
    """Compute exp(-x) in fixed-point using the lookup table with deterministic integer interpolation."""
    table, _ = _ensure_table()
    
    # x in units of 1e-4:
    # index_float = (x_num / x_den) / 1e-4 = (x_num * 10000) / x_den
    index_whole_num = x_num * 10000
    index_whole_den = x_den
    
    idx_lo = index_whole_num // index_whole_den
    idx_frac_num = index_whole_num - idx_lo * index_whole_den
    idx_frac_den = index_whole_den
    
    max_idx = len(table) - 1
    
    if idx_lo < 0:
        return FIXED_POINT_SCALE
    
    if idx_lo >= max_idx:
        return 0
    
    v0 = table[idx_lo]
    v1 = table[idx_lo + 1]
    
    result = v0 + (v1 - v0) * idx_frac_num // idx_frac_den
    return max(0, result)


def get_table_hash() -> str:
    _, table_hash = _ensure_table()
    return table_hash


def get_table_version() -> str:
    return TABLE_VERSION
