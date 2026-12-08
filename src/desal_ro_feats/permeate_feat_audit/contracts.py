"""Contracts for hash-chained SWRO feature audit ledger and tamper detection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class AuditAppendRequest:
    """Payload submitted to append a single feature frame decision to the ledger."""

    rack_id: str
    decision_ts: str
    contract_version: int
    config_hash: str
    fallback_tier: str
    dose_mg_l: float
    frame_digest: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChainVerificationResult:
    """Outcome of verifying SHA-256 hash-chain integrity across the ledger."""

    valid: bool
    total_entries: int
    head_hash: str
    broken_seq_id: int | None = None
    reason_code: str | None = None
    detail: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "total_entries": self.total_entries,
            "head_hash": self.head_hash,
            "broken_seq_id": self.broken_seq_id,
            "reason_code": self.reason_code,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class LedgerEpochSummary:
    """Cached summary of audit records anchored to the current config_hash."""

    active_config_hash: str
    total_records: int
    epoch_records: int
    tier_counts: dict[str, int]
    head_hash: str
    chain_valid: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_config_hash": self.active_config_hash,
            "total_records": self.total_records,
            "epoch_records": self.epoch_records,
            "tier_counts": dict(self.tier_counts),
            "head_hash": self.head_hash,
            "chain_valid": self.chain_valid,
        }
