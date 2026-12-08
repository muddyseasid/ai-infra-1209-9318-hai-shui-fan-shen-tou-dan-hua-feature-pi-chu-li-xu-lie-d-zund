"""Welford one-pass and Chan parallel statistics preventing catastrophic cancellation."""

from __future__ import annotations

from decimal import Decimal, getcontext
import math
from typing import Iterable, Sequence

from .contracts import (
    ChannelStatSnapshot,
    RackStatBundle,
    WelfordAccumulator,
    WelfordPolicy,
)


def decimal_variance_oracle(values: Sequence[float], sample: bool = False) -> tuple[float, float]:
    """High-precision Decimal reference (mean, variance) for numerical verification."""
    if not values:
        return 0.0, 0.0
    ctx = getcontext()
    prev_prec = ctx.prec
    ctx.prec = 50
    try:
        dec_vals = [Decimal(str(v)) for v in values]
        n = Decimal(len(dec_vals))
        mean_d = sum(dec_vals) / n
        sq_diff = sum((x - mean_d) * (x - mean_d) for x in dec_vals)
        denom = Decimal(len(dec_vals) - 1) if (sample and len(dec_vals) > 1) else n
        var_d = sq_diff / denom if denom > 0 else Decimal(0)
        return float(mean_d), float(var_d)
    finally:
        ctx.prec = prev_prec


class SdiWelfordStatService:
    """Computes cancellation-safe online statistics and zero-variance guarded z-scores."""

    def __init__(self, policy: WelfordPolicy | None = None) -> None:
        self.policy = policy or WelfordPolicy()
        self.policy.validate()

    @staticmethod
    def update(acc: WelfordAccumulator, value: float) -> WelfordAccumulator:
        """Update Welford accumulator in-place with a single finite observation."""
        if not math.isfinite(value):
            raise ValueError(f"non-finite observation rejected by Welford update: {value}")
        acc.count += 1
        delta = value - acc.mean
        acc.mean += delta / acc.count
        delta2 = value - acc.mean
        acc.m2 += delta * delta2
        return acc

    @staticmethod
    def merge_accumulators(left: WelfordAccumulator, right: WelfordAccumulator) -> WelfordAccumulator:
        """Merge two Welford accumulators using Chan's parallel formula."""
        if left.count == 0:
            return right.copy()
        if right.count == 0:
            return left.copy()
        total = left.count + right.count
        delta = right.mean - left.mean
        combined_mean = left.mean + delta * (right.count / total)
        combined_m2 = (
            left.m2
            + right.m2
            + (delta * delta) * (left.count * right.count / total)
        )
        return WelfordAccumulator(count=total, mean=combined_mean, m2=max(combined_m2, 0.0))

    def summarize_series(
        self,
        channel: str,
        values: Iterable[float],
        sample: bool = False,
    ) -> ChannelStatSnapshot:
        """Compute Welford mean, variance, eps-guarded stddev, and z-score for a series."""
        acc = WelfordAccumulator()
        latest = 0.0
        for val in values:
            self.update(acc, float(val))
            latest = float(val)

        if acc.count == 0:
            return ChannelStatSnapshot(
                channel=channel,
                count=0,
                mean=0.0,
                variance=0.0,
                stddev=math.sqrt(self.policy.eps),
                latest_value=0.0,
                z_score=0.0,
                is_zero_variance=True,
            )

        denom = (acc.count - 1) if (sample and acc.count > 1) else acc.count
        raw_var = max(acc.m2 / denom, 0.0) if denom > 0 else 0.0
        is_zero_var = raw_var <= self.policy.zero_var_tol or acc.count < 2
        # Place eps strictly inside sqrt(var + eps) to eliminate div0 and preserve finite gradients
        safe_std = math.sqrt(raw_var + self.policy.eps)
        if is_zero_var:
            z_val = 0.0
        else:
            raw_z = (latest - acc.mean) / safe_std
            z_val = max(-self.policy.z_clip_abs, min(self.policy.z_clip_abs, raw_z))

        return ChannelStatSnapshot(
            channel=channel,
            count=acc.count,
            mean=acc.mean,
            variance=raw_var,
            stddev=safe_std,
            latest_value=latest,
            z_score=z_val,
            is_zero_variance=is_zero_var,
        )

    def summarize_rack_channels(
        self,
        rack_id: str,
        tmp_series: Sequence[float],
        sdi_series: Sequence[float],
        ec_series: Sequence[float],
        recovery_series: Sequence[float],
    ) -> RackStatBundle:
        """Compute Welford statistics across the four primary SWRO sensor channels."""
        tmp_snap = self.summarize_series("tmp_kpa", tmp_series)
        sdi_snap = self.summarize_series("sdi15", sdi_series)
        ec_snap = self.summarize_series("ec_us_cm", ec_series)
        rec_snap = self.summarize_series("recovery_pct", recovery_series)
        frozen = tuple(
            snap.channel
            for snap in (tmp_snap, sdi_snap, ec_snap, rec_snap)
            if snap.is_zero_variance
        )
        return RackStatBundle(
            rack_id=rack_id,
            tmp_kpa=tmp_snap,
            sdi15=sdi_snap,
            ec_us_cm=ec_snap,
            recovery_pct=rec_snap,
            frozen_channels=frozen,
        )
