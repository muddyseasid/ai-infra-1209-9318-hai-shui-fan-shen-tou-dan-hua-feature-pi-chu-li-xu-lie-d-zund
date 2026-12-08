"""Numerically stable Welford statistics for SWRO SDI15, conductivity, and TMP."""

from .contracts import (
    ChannelStatSnapshot,
    RackStatBundle,
    WelfordAccumulator,
    WelfordPolicy,
)
from .service import SdiWelfordStatService, decimal_variance_oracle

__all__ = [
    "ChannelStatSnapshot",
    "RackStatBundle",
    "SdiWelfordStatService",
    "WelfordAccumulator",
    "WelfordPolicy",
    "decimal_variance_oracle",
]
