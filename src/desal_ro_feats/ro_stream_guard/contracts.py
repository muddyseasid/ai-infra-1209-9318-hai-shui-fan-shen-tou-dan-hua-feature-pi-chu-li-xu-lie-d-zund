"""Data contracts for point-in-time SWRO membrane telemetry stream filtering."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


REASON_FUTURE_TMP_LEAK = "FUTURE_TMP_LEAK"
REASON_SAME_TICK_LEAK = "SAME_TICK_LEAK"
REASON_STALE_WINDOW = "STALE_TELEMETRY_WINDOW"
REASON_DUPLICATE_EVENT = "DUPLICATE_EVENT_ID"
REASON_INVALID_TIMESTAMP = "INVALID_TIMESTAMP"
REASON_NONFINITE_READING = "NONFINITE_READING"


@dataclass(frozen=True)
class StreamGuardPolicy:
    """Configuration governing causal telemetry admission and watermark bounds."""

    max_staleness_sec: int = 900
    allow_same_tick: bool = False
    require_timezone: bool = True
    min_tmp_value: float = 0.0
    max_tmp_value: float = 5000.0

    def validate(self) -> None:
        if self.max_staleness_sec <= 0:
            raise ValueError("max_staleness_sec must be positive")
        if self.min_tmp_value < 0.0 or self.max_tmp_value <= self.min_tmp_value:
            raise ValueError("invalid TMP bounds in StreamGuardPolicy")


@dataclass(frozen=True)
class RoTelemetryEvent:
    """Raw single telemetry sample emitted by a desalination RO train."""

    event_id: str
    rack_id: str
    event_ts: str
    tmp_val: float
    recovery_val: float
    ec_val: float
    sdi15: float
    temp_c: float
    permeate_flux_lmh: float
    intake_ntu: float | None = None
    intake_status: str = "ONLINE"
    intake_ts: str | None = None
    uf_permeate_ntu: float | None = None
    uf_status: str = "ONLINE"
    schema_rev: str = "v3_fouling_comp"
    tidal_phase: str = "spring_flood"
    season: str = "monsoon"

    @classmethod
    def from_dict(cls, raw: dict[str, Any], rack_id: str, schema_rev: str, tidal_phase: str, season: str) -> "RoTelemetryEvent":
        return cls(
            event_id=str(raw["event_id"]),
            rack_id=rack_id,
            event_ts=str(raw["event_ts"]),
            tmp_val=float(raw["tmp_val"]),
            recovery_val=float(raw["recovery_val"]),
            ec_val=float(raw["ec_val"]),
            sdi15=float(raw["sdi15"]),
            temp_c=float(raw["temp_c"]),
            permeate_flux_lmh=float(raw["permeate_flux_lmh"]),
            intake_ntu=None if raw.get("intake_ntu") is None else float(raw["intake_ntu"]),
            intake_status=str(raw.get("intake_status", "ONLINE")),
            intake_ts=None if raw.get("intake_ts") is None else str(raw["intake_ts"]),
            uf_permeate_ntu=None if raw.get("uf_permeate_ntu") is None else float(raw["uf_permeate_ntu"]),
            uf_status=str(raw.get("uf_status", "ONLINE")),
            schema_rev=schema_rev,
            tidal_phase=tidal_phase,
            season=season,
        )


@dataclass(frozen=True)
class RejectedTelemetryRecord:
    """Rejected telemetry item with causal audit reason code."""

    event_id: str
    rack_id: str
    event_ts: str
    decision_ts: str
    reason_code: str
    detail: str


@dataclass(frozen=True)
class CausalStreamResult:
    """Strictly causal telemetry slice and point-in-time trajectory metrics."""

    rack_id: str
    decision_ts: str
    decision_ts_ms: int
    admitted_events: tuple[RoTelemetryEvent, ...]
    rejected_records: tuple[RejectedTelemetryRecord, ...]
    out_of_order_count: int
    causal_tmp_slope_per_hr: float
    latest_event_age_sec: float | None
    reason_counts: dict[str, int] = field(default_factory=dict)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "rack_id": self.rack_id,
            "decision_ts": self.decision_ts,
            "admitted_count": len(self.admitted_events),
            "rejected_count": len(self.rejected_records),
            "out_of_order_count": self.out_of_order_count,
            "causal_tmp_slope_per_hr": round(self.causal_tmp_slope_per_hr, 6),
            "latest_event_age_sec": self.latest_event_age_sec,
            "reason_counts": dict(self.reason_counts),
        }
