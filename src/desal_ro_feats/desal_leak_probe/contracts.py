"""Contracts for SWRO leakage detection, slice evaluation, and PSI drift checks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


STATUS_OK = "OK"
STATUS_EMPTY_SLICE = "EMPTY_SLICE"
STATUS_ALL_NEGATIVE = "ALL_NEGATIVE_NO_POSITIVES"
STATUS_ALL_POSITIVE = "ALL_POSITIVE"
STATUS_NO_PRED_POS = "NO_PREDICTED_POSITIVES"


@dataclass(frozen=True)
class ProbeConfig:
    """Thresholds for offline slice calibration, PSI drift, and classification."""

    decision_threshold: float = 0.5
    max_psi: float = 0.25
    max_ece: float = 0.12
    psi_bins: int = 5
    ece_bins: int = 5
    psi_eps: float = 1e-9

    def validate(self) -> None:
        if not (0.0 < self.decision_threshold < 1.0):
            raise ValueError("decision_threshold must lie in (0, 1)")
        if self.psi_bins < 2 or self.ece_bins < 2:
            raise ValueError("psi_bins and ece_bins must be >= 2")
        if self.psi_eps <= 0.0:
            raise ValueError("psi_eps must be strictly positive")


@dataclass(frozen=True)
class SliceSample:
    """Labeled fouling/scale risk prediction for offline slice evaluation."""

    rack_id: str
    prob: float
    label: int


@dataclass(frozen=True)
class SliceEvalMetrics:
    """Imbalance-safe evaluation metrics for a single SWRO cohort slice."""

    slice_name: str
    status: str
    total_count: int
    positive_count: int
    negative_count: int
    precision: float
    recall: float
    f1: float
    pr_auc: float
    ece: float
    false_positive_rate: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "slice_name": self.slice_name,
            "status": self.status,
            "total_count": self.total_count,
            "positive_count": self.positive_count,
            "negative_count": self.negative_count,
            "precision": round(self.precision, 6),
            "recall": round(self.recall, 6),
            "f1": round(self.f1, 6),
            "pr_auc": round(self.pr_auc, 6),
            "ece": round(self.ece, 6),
            "false_positive_rate": round(self.false_positive_rate, 6),
        }


@dataclass(frozen=True)
class LeakInvarianceResult:
    """Differential probe verifying zero feature drift under future event perturbation."""

    invariant: bool
    max_abs_diff: float
    checked_fields: int


@dataclass(frozen=True)
class DriftProbeReport:
    """Aggregated offline evaluation across PSI drift and cohort slices."""

    psi_score: float
    psi_alert: bool
    slices: tuple[SliceEvalMetrics, ...]
    ece_alert_slices: tuple[str, ...]
    leak_invariance: LeakInvarianceResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "psi_score": round(self.psi_score, 6),
            "psi_alert": self.psi_alert,
            "slices": [s.to_dict() for s in self.slices],
            "ece_alert_slices": list(self.ece_alert_slices),
            "leak_invariance": None
            if self.leak_invariance is None
            else {
                "invariant": self.leak_invariance.invariant,
                "max_abs_diff": self.leak_invariance.max_abs_diff,
                "checked_fields": self.leak_invariance.checked_fields,
            },
        }
