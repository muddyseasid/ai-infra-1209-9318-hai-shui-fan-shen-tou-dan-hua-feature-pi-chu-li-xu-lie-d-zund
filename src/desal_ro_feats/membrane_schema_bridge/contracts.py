"""Contracts for multi-generation SWRO membrane feature bridging and DAG checks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class FeatureGraphCycleError(ValueError):
    """Raised when the derived feature dependency DAG contains a cycle or self-loop."""

    def __init__(self, cycle_path: list[str], message: str | None = None) -> None:
        self.cycle_path = cycle_path
        detail = message or f"ERR_FEATURE_DAG_CYCLE: {' -> '.join(cycle_path)}"
        super().__init__(detail)


class UnknownSchemaVersionError(KeyError):
    """Raised when a telemetry sample declares an unsupported membrane contract schema."""


@dataclass(frozen=True)
class RawMembraneSample:
    """Versioned raw SWRO membrane measurement before canonical unit bridging."""

    event_id: str
    rack_id: str
    event_ts: str
    schema_rev: str
    tmp_val: float
    recovery_val: float
    ec_val: float
    sdi15: float
    temp_c: float
    permeate_flux_lmh: float
    turbidity_effective_ntu: float


@dataclass(frozen=True)
class FeatureDagSpec:
    """Adjacency list mapping each derived node to its upstream dependency names."""

    dependencies: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: {
            "tmp_kpa_norm": (),
            "recovery_pct_norm": (),
            "ec_us_cm_norm": (),
            "turbidity_effective_ntu": (),
            "osmotic_margin_kpa": ("ec_us_cm_norm", "recovery_pct_norm"),
            "specific_flux_lmh_bar": ("tmp_kpa_norm", "osmotic_margin_kpa"),
            "fouling_resistance_index": ("tmp_kpa_norm", "turbidity_effective_ntu", "specific_flux_lmh_bar"),
            "dosing_priority_signal": ("fouling_resistance_index", "osmotic_margin_kpa"),
        }
    )

    @classmethod
    def from_mapping(cls, raw: dict[str, list[str] | tuple[str, ...]]) -> "FeatureDagSpec":
        normalized = {str(k): tuple(str(dep) for dep in v) for k, v in raw.items()}
        return cls(dependencies=normalized)


@dataclass(frozen=True)
class SchemaBridgeConfig:
    """Active contract parameters driving unit conversion and feature cache keys."""

    contract_version: int
    config_hash: str
    compaction_factor: float = 1.035
    tmp_bin_edges_kpa: tuple[float, ...] = (850.0, 1050.0, 1250.0, 1450.0, 1700.0)
    recovery_target_pct: float = 45.0


@dataclass(frozen=True)
class BridgedFeatureFrame:
    """Canonical bridged feature vector aligned to the active SWRO contract hash."""

    event_id: str
    rack_id: str
    event_ts: str
    source_schema_rev: str
    contract_version: int
    config_hash: str
    tmp_kpa: float
    tmp_bin_index: int
    recovery_pct: float
    ec_us_cm: float
    sdi15: float
    temp_c: float
    tcf_factor: float
    turbidity_effective_ntu: float
    osmotic_margin_kpa: float
    specific_flux_lmh_bar: float
    fouling_resistance_index: float
    dosing_priority_signal: float
    eval_order: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "rack_id": self.rack_id,
            "event_ts": self.event_ts,
            "source_schema_rev": self.source_schema_rev,
            "contract_version": self.contract_version,
            "config_hash": self.config_hash,
            "tmp_kpa": round(self.tmp_kpa, 4),
            "tmp_bin_index": self.tmp_bin_index,
            "recovery_pct": round(self.recovery_pct, 4),
            "ec_us_cm": round(self.ec_us_cm, 4),
            "sdi15": round(self.sdi15, 4),
            "temp_c": round(self.temp_c, 3),
            "tcf_factor": round(self.tcf_factor, 6),
            "turbidity_effective_ntu": round(self.turbidity_effective_ntu, 4),
            "osmotic_margin_kpa": round(self.osmotic_margin_kpa, 4),
            "specific_flux_lmh_bar": round(self.specific_flux_lmh_bar, 6),
            "fouling_resistance_index": round(self.fouling_resistance_index, 6),
            "dosing_priority_signal": round(self.dosing_priority_signal, 6),
        }
