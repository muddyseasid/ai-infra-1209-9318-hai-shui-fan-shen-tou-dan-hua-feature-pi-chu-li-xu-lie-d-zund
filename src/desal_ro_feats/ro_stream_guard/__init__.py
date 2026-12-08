"""Point-in-time causal telemetry stream guard for SWRO membrane dosing."""

from .contracts import (
    CausalStreamResult,
    RejectedTelemetryRecord,
    RoTelemetryEvent,
    StreamGuardPolicy,
)
from .service import RoStreamGuardService, parse_utc_epoch_ms

__all__ = [
    "CausalStreamResult",
    "RejectedTelemetryRecord",
    "RoStreamGuardService",
    "RoTelemetryEvent",
    "StreamGuardPolicy",
    "parse_utc_epoch_ms",
]
