"""Imbalance-safe cohort evaluation, PSI drift detection, and leakage invariance probe."""

from __future__ import annotations

import math
from typing import Mapping, Sequence

from .contracts import (
    DriftProbeReport,
    LeakInvarianceResult,
    ProbeConfig,
    STATUS_ALL_NEGATIVE,
    STATUS_ALL_POSITIVE,
    STATUS_EMPTY_SLICE,
    STATUS_NO_PRED_POS,
    STATUS_OK,
    SliceEvalMetrics,
    SliceSample,
)


class DesalLeakProbeService:
    """Evaluates SWRO dosing slices with zero-division immunity and PSI drift alarms."""

    def __init__(self, config: ProbeConfig | None = None) -> None:
        self.config = config or ProbeConfig()
        self.config.validate()

    def evaluate_slice(
        self,
        slice_name: str,
        samples: Sequence[SliceSample],
    ) -> SliceEvalMetrics:
        """Compute precision/recall/F1/PR-AUC/ECE handling empty and all-negative slices."""
        n = len(samples)
        if n == 0:
            return SliceEvalMetrics(
                slice_name=slice_name,
                status=STATUS_EMPTY_SLICE,
                total_count=0,
                positive_count=0,
                negative_count=0,
                precision=0.0,
                recall=0.0,
                f1=0.0,
                pr_auc=0.0,
                ece=0.0,
                false_positive_rate=0.0,
            )

        pos = sum(1 for s in samples if int(s.label) == 1)
        neg = n - pos
        thresh = self.config.decision_threshold

        tp = sum(1 for s in samples if s.prob >= thresh and int(s.label) == 1)
        fp = sum(1 for s in samples if s.prob >= thresh and int(s.label) == 0)
        fn = sum(1 for s in samples if s.prob < thresh and int(s.label) == 1)

        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / (tp + fn) if (tp + fn) > 0 else 0.0
        f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0.0 else 0.0
        fpr = fp / neg if neg > 0 else 0.0
        ece = self._compute_ece(samples, self.config.ece_bins)

        if pos == 0:
            return SliceEvalMetrics(
                slice_name=slice_name,
                status=STATUS_ALL_NEGATIVE,
                total_count=n,
                positive_count=0,
                negative_count=neg,
                precision=0.0,
                recall=0.0,
                f1=0.0,
                pr_auc=0.0,
                ece=ece,
                false_positive_rate=fpr,
            )

        pr_auc = self._compute_pr_auc(samples, pos)
        if neg == 0:
            status = STATUS_ALL_POSITIVE
        elif (tp + fp) == 0:
            status = STATUS_NO_PRED_POS
        else:
            status = STATUS_OK

        return SliceEvalMetrics(
            slice_name=slice_name,
            status=status,
            total_count=n,
            positive_count=pos,
            negative_count=neg,
            precision=precision,
            recall=recall,
            f1=f1,
            pr_auc=pr_auc,
            ece=ece,
            false_positive_rate=fpr,
        )

    def compute_psi(
        self,
        baseline_scores: Sequence[float],
        current_scores: Sequence[float],
    ) -> float:
        """Compute Population Stability Index across [0, 1] bins with epsilon floor."""
        if not baseline_scores or not current_scores:
            return 0.0
        bins = self.config.psi_bins
        eps = self.config.psi_eps
        base_counts = [0] * bins
        curr_counts = [0] * bins

        for val in baseline_scores:
            idx = min(bins - 1, max(0, int(max(0.0, min(0.999999, float(val))) * bins)))
            base_counts[idx] += 1
        for val in current_scores:
            idx = min(bins - 1, max(0, int(max(0.0, min(0.999999, float(val))) * bins)))
            curr_counts[idx] += 1

        n_base = float(len(baseline_scores))
        n_curr = float(len(current_scores))
        psi = 0.0
        for b_cnt, c_cnt in zip(base_counts, curr_counts):
            p = max(b_cnt / n_base, eps)
            q = max(c_cnt / n_curr, eps)
            psi += (q - p) * math.log(q / p)
        return max(psi, 0.0)

    @staticmethod
    def check_future_leak_invariance(
        baseline_vector: Sequence[float],
        perturbed_future_vector: Sequence[float],
        atol: float = 1e-12,
    ) -> LeakInvarianceResult:
        """Verify causal feature vectors remain unchanged after future-window perturbations."""
        if len(baseline_vector) != len(perturbed_future_vector):
            return LeakInvarianceResult(
                invariant=False,
                max_abs_diff=float("inf"),
                checked_fields=min(len(baseline_vector), len(perturbed_future_vector)),
            )
        if not baseline_vector:
            return LeakInvarianceResult(invariant=True, max_abs_diff=0.0, checked_fields=0)
        max_diff = max(abs(a - b) for a, b in zip(baseline_vector, perturbed_future_vector))
        return LeakInvarianceResult(
            invariant=max_diff <= atol,
            max_abs_diff=max_diff,
            checked_fields=len(baseline_vector),
        )

    def evaluate_suite(
        self,
        baseline_scores: Sequence[float],
        current_scores: Sequence[float],
        slices_map: Mapping[str, Sequence[SliceSample]],
        leak_invariance: LeakInvarianceResult | None = None,
    ) -> DriftProbeReport:
        """Run full offline evaluation across PSI drift and all named SWRO slices."""
        psi = self.compute_psi(baseline_scores, current_scores)
        eval_slices = tuple(
            self.evaluate_slice(name, samples)
            for name, samples in sorted(slices_map.items())
        )
        ece_alerts = tuple(
            s.slice_name
            for s in eval_slices
            if s.total_count > 0 and s.ece > self.config.max_ece
        )
        return DriftProbeReport(
            psi_score=psi,
            psi_alert=psi > self.config.max_psi,
            slices=eval_slices,
            ece_alert_slices=ece_alerts,
            leak_invariance=leak_invariance,
        )

    @staticmethod
    def _compute_ece(samples: Sequence[SliceSample], num_bins: int) -> float:
        n = len(samples)
        if n == 0:
            return 0.0
        bucket_probs: list[list[float]] = [[] for _ in range(num_bins)]
        bucket_labels: list[list[int]] = [[] for _ in range(num_bins)]
        for s in samples:
            p = max(0.0, min(1.0, float(s.prob)))
            idx = min(num_bins - 1, int(p * num_bins))
            bucket_probs[idx].append(p)
            bucket_labels[idx].append(int(s.label))
        ece = 0.0
        for probs, labels in zip(bucket_probs, bucket_labels):
            if not probs:
                continue
            avg_conf = sum(probs) / len(probs)
            avg_acc = sum(labels) / len(labels)
            ece += (len(probs) / n) * abs(avg_acc - avg_conf)
        return ece

    @staticmethod
    def _compute_pr_auc(samples: Sequence[SliceSample], total_pos: int) -> float:
        if total_pos <= 0:
            return 0.0
        ranked = sorted(samples, key=lambda s: float(s.prob), reverse=True)
        tp = 0
        fp = 0
        prev_recall = 0.0
        prev_prec = 1.0
        area = 0.0
        for s in ranked:
            if int(s.label) == 1:
                tp += 1
            else:
                fp += 1
            recall = tp / total_pos
            prec = tp / (tp + fp)
            area += (recall - prev_recall) * ((prec + prev_prec) * 0.5)
            prev_recall = recall
            prev_prec = prec
        return max(0.0, min(1.0, area))
