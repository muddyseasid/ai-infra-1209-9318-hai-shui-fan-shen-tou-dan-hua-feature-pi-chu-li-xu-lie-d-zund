"""Data contracts for Welford one-pass SWRO sensor statistics."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class WelfordPolicy:
    """Numerical stability parameters for online variance and z-score normalization."""

    eps: float = 1e-8
    zero_var_tol: float = 1e-12
    z_clip_abs: float = 8.0

    def validate(self) -> None:
        if self.eps <= 0.0:
            raise ValueError("eps must be strictly positive")
        if self.zero_var_tol < 0.0:
            raise ValueError("zero_var_tol must be non-negative")
        if self.z_clip_abs <= 0.0:
            raise ValueError("z_clip_abs must be positive")


@dataclass
class WelfordAccumulator:
    """Mutable Welford state (count, running mean, and sum of squared deviations m2)."""

    count: int = 0
    mean: float = 0.0
    m2: float = 0.0

    def copy(self) -> "WelfordAccumulator":
        return WelfordAccumulator(count=self.count, mean=self.mean, m2=self.m2)


@dataclass(frozen=True)
class ChannelStatSnapshot:
    """Immutable standardized output for a single desalination sensor channel."""

    channel: str
    count: int
    mean: float
    variance: float
    stddev: float
    latest_value: float
    z_score: float
    is_zero_variance: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "count": self.count,
            "mean": round(self.mean, 8),
            "variance": round(self.variance, 10),
            "stddev": round(self.stddev, 8),
            "latest_value": round(self.latest_value, 6),
            "z_score": round(self.z_score, 6),
            "is_zero_variance": self.is_zero_variance,
        }


@dataclass(frozen=True)
class RackStatBundle:
    """Complete multi-channel Welford statistical summary for a single RO train."""

    rack_id: str
    tmp_kpa: ChannelStatSnapshot
    sdi15: ChannelStatSnapshot
    ec_us_cm: ChannelStatSnapshot
    recovery_pct: ChannelStatSnapshot
    frozen_channels: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rack_id": self.rack_id,
            "tmp_kpa": self.tmp_kpa.to_dict(),
            "sdi15": self.sdi15.to_dict(),
            "ec_us_cm": self.ec_us_cm.to_dict(),
            "recovery_pct": self.recovery_pct.to_dict(),
            "frozen_channels": list(self.frozen_channels),
        }
