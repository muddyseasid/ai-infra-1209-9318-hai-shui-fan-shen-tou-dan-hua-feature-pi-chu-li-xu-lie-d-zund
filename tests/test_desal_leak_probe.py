"""Unit tests for desal_leak_probe empty/all-negative zero-div protection and PSI drift."""

from __future__ import annotations

import math
import unittest

from desal_ro_feats.desal_leak_probe import (
    DesalLeakProbeService,
    ProbeConfig,
    SliceSample,
)


class TestDesalLeakProbe(unittest.TestCase):
    def setUp(self) -> None:
        self.probe = DesalLeakProbeService(ProbeConfig(decision_threshold=0.5, max_psi=0.25, max_ece=0.12))

    def test_empty_slice_returns_explicit_status_without_div0(self) -> None:
        res = self.probe.evaluate_slice("maintenance_bypass_empty", [])
        self.assertEqual(res.status, "EMPTY_SLICE")
        self.assertEqual(res.total_count, 0)
        self.assertEqual(res.precision, 0.0)
        self.assertEqual(res.recall, 0.0)
        self.assertEqual(res.pr_auc, 0.0)

    def test_all_negative_slice_protected_against_zero_positives(self) -> None:
        samples = [
            SliceSample("RO-B1", prob=0.22, label=0),
            SliceSample("RO-B2", prob=0.14, label=0),
            SliceSample("RO-B3", prob=0.61, label=0),
        ]
        res = self.probe.evaluate_slice("neap_ebb_dry_all_negative", samples)
        self.assertEqual(res.status, "ALL_NEGATIVE_NO_POSITIVES")
        self.assertEqual(res.positive_count, 0)
        self.assertEqual(res.recall, 0.0)
        self.assertEqual(res.pr_auc, 0.0)
        self.assertAlmostEqual(res.false_positive_rate, 1.0 / 3.0, places=6)

    def test_nominal_slice_computes_pr_auc_and_ece(self) -> None:
        samples = [
            SliceSample("R1", prob=0.88, label=1),
            SliceSample("R2", prob=0.74, label=1),
            SliceSample("R3", prob=0.62, label=1),
            SliceSample("R4", prob=0.41, label=0),
            SliceSample("R5", prob=0.19, label=0),
            SliceSample("R6", prob=0.12, label=0),
        ]
        res = self.probe.evaluate_slice("spring_flood_monsoon", samples)
        self.assertEqual(res.status, "OK")
        self.assertAlmostEqual(res.precision, 1.0, places=6)
        self.assertAlmostEqual(res.recall, 1.0, places=6)
        self.assertAlmostEqual(res.f1, 1.0, places=6)
        self.assertGreater(res.pr_auc, 0.95)
        self.assertTrue(math.isfinite(res.ece))

    def test_psi_detects_severe_distribution_shift(self) -> None:
        base = [0.12, 0.18, 0.22, 0.27, 0.31, 0.15, 0.21, 0.29]
        shifted = [0.81, 0.85, 0.89, 0.92, 0.94, 0.88, 0.91, 0.95]
        psi_stable = self.probe.compute_psi(base, base)
        psi_drift = self.probe.compute_psi(base, shifted)
        self.assertAlmostEqual(psi_stable, 0.0, places=9)
        self.assertGreater(psi_drift, 1.0)

    def test_future_leak_invariance_check(self) -> None:
        inv = self.probe.check_future_leak_invariance([1140.0, 2.9, 18.0], [1140.0, 2.9, 18.0])
        self.assertTrue(inv.invariant)
        self.assertEqual(inv.max_abs_diff, 0.0)

        leaked = self.probe.check_future_leak_invariance([1140.0, 2.9], [1620.0, 2.9])
        self.assertFalse(leaked.invariant)
        self.assertAlmostEqual(leaked.max_abs_diff, 480.0, places=6)

    def test_evaluate_suite_aggregates_alerts(self) -> None:
        report = self.probe.evaluate_suite(
            baseline_scores=[0.1, 0.2, 0.3, 0.2, 0.1],
            current_scores=[0.85, 0.9, 0.95, 0.88, 0.92],
            slices_map={
                "empty": [],
                "overconfident": [SliceSample("R1", prob=0.95, label=0), SliceSample("R2", prob=0.92, label=0)],
            },
        )
        self.assertTrue(report.psi_alert)
        self.assertIn("overconfident", report.ece_alert_slices)


if __name__ == "__main__":
    unittest.main()
