"""Optimistic-lock SWRO feature contract vault and config_hash invalidation bus."""

from .contracts import (
    ConfigInvalidationEvent,
    ContractParameters,
    ContractSnapshot,
    ContractUpgradeRequest,
)
from .service import DesalContractVaultService, compute_config_hash

__all__ = [
    "ConfigInvalidationEvent",
    "ContractParameters",
    "ContractSnapshot",
    "ContractUpgradeRequest",
    "DesalContractVaultService",
    "compute_config_hash",
]
