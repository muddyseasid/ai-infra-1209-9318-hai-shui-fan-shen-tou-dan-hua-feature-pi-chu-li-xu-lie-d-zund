"""Contracts for batch-invariant SWRO antiscalant dosing feature packing."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


FEATURE_NAMES: tuple[str, ...] = (
    "tmp_kpa",
    "sdi15",
    "ec_us_cm",
    "turbidity_effective_ntu",
    "fouling_resistance_index",
    "osmotic_margin_kpa",
)


@dataclass(frozen=True)
class RackStepFeatures:
    """Single valid timestep feature tuple for an RO train."""

    event_id: str
    event_ts: str
    tmp_kpa: float
    sdi15: float
    ec_us_cm: float
    turbidity_effective_ntu: float
    fouling_resistance_index: float
    osmotic_margin_kpa: float

    def as_vector(self) -> tuple[float, ...]:
        return (
            self.tmp_kpa,
            self.sdi15,
            self.ec_us_cm,
            self.turbidity_effective_ntu,
            self.fouling_resistance_index,
            self.osmotic_margin_kpa,
        )


@dataclass(frozen=True)
class RackFeatureSequence:
    """Variable-length sequence of causal feature frames for one SWRO rack."""

    rack_id: str
    steps: tuple[RackStepFeatures, ...]
    ood_rejected: bool = False
    fallback_tier: str = "TIER1_ONLINE_NEPHELO"


@dataclass(frozen=True)
class BatchPackConfig:
    """Scoring weights and causal smoothing parameters for antiscalant dosing."""

    ema_alpha: float = 0.35
    base_dose_mg_l: float = 1.85
    min_dose_mg_l: float = 0.8
    max_dose_mg_l: float = 6.5
    ood_clamp_dose_mg_l: float = 4.2
    welford_eps: float = 1e-8
    weights: dict[str, float] = field(
        default_factory=lambda: {
            "tmp_z": 0.42,
            "sdi_z": 0.31,
            "ec_z": 0.18,
            "turb_norm": 0.54,
            "fouling_idx": 0.48,
            "ema_fouling": 0.27,
        }
    )

    def validate(self) -> None:
        if not (0.0 < self.ema_alpha <= 1.0):
            raise ValueError("ema_alpha must lie in (0, 1]")
        if self.min_dose_mg_l < 0.0 or self.max_dose_mg_l <= self.min_dose_mg_l:
            raise ValueError("invalid dose clamping bounds")
        if self.welford_eps <= 0.0:
            raise ValueError("welford_eps must be positive")


@dataclass(frozen=True)
class PackedDoseBatch:
    """Right-padded 3D batch tensor [B, T_max, F] with validity mask [B, T_max]."""

    rack_ids: tuple[str, ...]
    tensor: tuple[tuple[tuple[float, ...], ...], ...]
    valid_mask: tuple[tuple[int, ...], ...]
    lengths: tuple[int, ...]
    max_len: int
    feature_dim: int


@dataclass(frozen=True)
class RackDoseScore:
    """Batch-invariant antiscalant dosing output for a single SWRO rack."""

    rack_id: str
    valid_steps: int
    recommended_dose_mg_l: float
    raw_score_logit: float
    ema_fouling_index: float
    tmp_z_latest: float
    sdi_z_latest: float
    ec_z_latest: float
    ood_clamped: bool
    frame_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rack_id": self.rack_id,
            "valid_steps": self.valid_steps,
            "recommended_dose_mg_l": round(self.recommended_dose_mg_l, 6),
            "raw_score_logit": round(self.raw_score_logit, 6),
            "ema_fouling_index": round(self.ema_fouling_index, 6),
            "tmp_z_latest": round(self.tmp_z_latest, 6),
            "sdi_z_latest": round(self.sdi_z_latest, 6),
            "ec_z_latest": round(self.ec_z_latest, 6),
            "ood_clamped": self.ood_clamped,
            "frame_digest": self.frame_digest,
        }
