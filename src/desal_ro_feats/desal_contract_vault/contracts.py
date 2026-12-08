"""Data contracts for versioned SWRO contract mutations and invalidation events."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ContractParameters:
    """Numerical and threshold parameters governed by an active feature contract."""

    tmp_bin_edges_kpa: tuple[float, ...] = (850.0, 1050.0, 1250.0, 1450.0, 1700.0)
    recovery_target_pct: float = 45.0
    sdi_alarm_limit: float = 3.5
    uf_proxy_gain: float = 12.5
    uf_proxy_bias: float = 0.18
    compaction_factor: float = 1.035
    ood_energy_threshold: float = -1.15

    def validate(self) -> None:
        if len(self.tmp_bin_edges_kpa) < 2:
            raise ValueError("tmp_bin_edges_kpa requires at least 2 bin boundaries")
        for a, b in zip(self.tmp_bin_edges_kpa, self.tmp_bin_edges_kpa[1:]):
            if b <= a:
                raise ValueError("tmp_bin_edges_kpa must be strictly increasing")
        if not (10.0 <= self.recovery_target_pct <= 70.0):
            raise ValueError("recovery_target_pct must be within [10, 70]")
        if self.uf_proxy_gain <= 0.0 or self.compaction_factor <= 0.0:
            raise ValueError("uf_proxy_gain and compaction_factor must be positive")

    def to_dict(self) -> dict[str, Any]:
        return {
            "tmp_bin_edges_kpa": list(self.tmp_bin_edges_kpa),
            "recovery_target_pct": self.recovery_target_pct,
            "sdi_alarm_limit": self.sdi_alarm_limit,
            "uf_proxy_gain": self.uf_proxy_gain,
            "uf_proxy_bias": self.uf_proxy_bias,
            "compaction_factor": self.compaction_factor,
            "ood_energy_threshold": self.ood_energy_threshold,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ContractParameters":
        return cls(
            tmp_bin_edges_kpa=tuple(float(x) for x in raw["tmp_bin_edges_kpa"]),
            recovery_target_pct=float(raw["recovery_target_pct"]),
            sdi_alarm_limit=float(raw["sdi_alarm_limit"]),
            uf_proxy_gain=float(raw["uf_proxy_gain"]),
            uf_proxy_bias=float(raw["uf_proxy_bias"]),
            compaction_factor=float(raw["compaction_factor"]),
            ood_energy_threshold=float(raw["ood_energy_threshold"]),
        )


@dataclass(frozen=True)
class ContractSnapshot:
    """Immutable view of a persisted SWRO feature contract revision."""

    contract_id: str
    version: int
    schema_rev: str
    config_hash: str
    effective_from_utc: str
    status: str
    parameters: ContractParameters
    updated_at_utc: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "version": self.version,
            "schema_rev": self.schema_rev,
            "config_hash": self.config_hash,
            "effective_from_utc": self.effective_from_utc,
            "status": self.status,
            "parameters": self.parameters.to_dict(),
            "updated_at_utc": self.updated_at_utc,
        }


@dataclass(frozen=True)
class ContractUpgradeRequest:
    """Optimistic-lock upgrade proposal specifying expected active version."""

    contract_id: str
    expected_version: int
    new_schema_rev: str
    effective_from_utc: str
    parameters: ContractParameters


@dataclass(frozen=True)
class ConfigInvalidationEvent:
    """Broadcast payload emitted when active contract version or config_hash rotates."""

    contract_id: str
    previous_version: int
    new_version: int
    previous_config_hash: str
    new_config_hash: str
    action: str
    notified_subscribers: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "previous_version": self.previous_version,
            "new_version": self.new_version,
            "previous_config_hash": self.previous_config_hash,
            "new_config_hash": self.new_config_hash,
            "action": self.action,
            "notified_subscribers": list(self.notified_subscribers),
        }
