"""Contracts for 3-tier SWRO turbidity analyzer outage fallback and OOD rejection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


TIER1_ONLINE_NEPHELO = "TIER1_ONLINE_NEPHELO"
TIER2_UF_PERMEATE_PROXY = "TIER2_UF_PERMEATE_PROXY"
TIER3_TIDAL_BASELINE = "TIER3_TIDAL_BASELINE"

DEFAULT_TIDAL_BASELINES: dict[str, float] = {
    "spring_flood:monsoon": 18.4,
    "spring_ebb:monsoon": 22.7,
    "neap_flood:monsoon": 11.9,
    "neap_ebb:monsoon": 14.3,
    "spring_flood:dry": 6.8,
    "spring_ebb:dry": 8.4,
    "neap_flood:dry": 4.1,
    "neap_ebb:dry": 5.0,
    "spring_flood:bloom": 14.6,
    "spring_ebb:bloom": 17.2,
    "neap_flood:bloom": 9.3,
    "neap_ebb:bloom": 10.8,
}


@dataclass(frozen=True)
class TurbidityOutagePolicy:
    """Versioned parameters for turbidity proxy fallback, calibration, and OOD gate."""

    config_hash: str = "default"
    max_ntu_age_sec: int = 120
    intake_min_ntu: float = 0.0
    intake_max_ntu: float = 200.0
    uf_proxy_gain: float = 12.5
    uf_proxy_bias: float = 0.18
    uf_max_ntu: float = 15.0
    calibration_temperature: float = 1.35
    ood_energy_threshold: float = -1.15
    ood_clamp_dose_mg_l: float = 4.2
    tidal_season_baselines: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_TIDAL_BASELINES))

    def validate(self) -> None:
        if self.max_ntu_age_sec <= 0:
            raise ValueError("max_ntu_age_sec must be positive")
        if self.calibration_temperature <= 0.0:
            raise ValueError("calibration_temperature must be strictly positive")
        if self.uf_proxy_gain <= 0.0:
            raise ValueError("uf_proxy_gain must be strictly positive")


@dataclass(frozen=True)
class TurbidityProbeInput:
    """Analyzer readings and tidal context for a single turbidity resolution request."""

    event_id: str
    rack_id: str
    decision_ts: str
    tidal_phase: str
    season: str
    intake_ntu: float | None
    intake_status: str
    intake_ts: str | None
    uf_permeate_ntu: float | None
    uf_status: str
    sdi15: float
    tmp_kpa_est: float


@dataclass(frozen=True)
class TurbidityResolution:
    """Resolved turbidity value, active fallback tier, calibrated risk, and OOD flag."""

    event_id: str
    rack_id: str
    config_hash: str
    effective_ntu: float
    tier: str
    fallback_reason: str
    raw_fouling_confidence: float
    calibrated_fouling_prob: float
    helmholtz_energy: float
    ood_rejected: bool
    ood_reason: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "rack_id": self.rack_id,
            "config_hash": self.config_hash,
            "effective_ntu": round(self.effective_ntu, 4),
            "tier": self.tier,
            "fallback_reason": self.fallback_reason,
            "raw_fouling_confidence": round(self.raw_fouling_confidence, 6),
            "calibrated_fouling_prob": round(self.calibrated_fouling_prob, 6),
            "helmholtz_energy": round(self.helmholtz_energy, 6),
            "ood_rejected": self.ood_rejected,
            "ood_reason": self.ood_reason,
        }
