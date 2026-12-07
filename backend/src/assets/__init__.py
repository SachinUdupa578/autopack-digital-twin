"""Authoritative 19 monitored asset groups and CAD subcomponent registry."""
from .registry import (
    CANONICAL_ASSET_IDS,
    AssetGroupDefinition,
    get_asset_registry,
    get_asset_definition,
    resolve_asset_id,
    list_asset_definitions,
)

__all__ = [
    "CANONICAL_ASSET_IDS",
    "AssetGroupDefinition",
    "get_asset_registry",
    "get_asset_definition",
    "resolve_asset_id",
    "list_asset_definitions",
]
