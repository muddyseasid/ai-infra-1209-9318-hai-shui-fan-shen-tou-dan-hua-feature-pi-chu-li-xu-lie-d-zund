"""Unit tests for sdi_welford_stat cancellation immunity and zero-variance protection."""

from __future__ import annotations

import math
import unittest

from desal_ro_feats.sdi_welford_stat import (
    SdiWelfordStatService,
    WelfordAccumulator,
    WelfordPolicy,
    decimal_variance_oracle,
)


class TestSdiWelfordStat(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = SdiWelfordStatService(WelfordPolicy(eps=1e-8))

    def test_high_offset_conductivity_resists_cancellation(self) -> None:
        series = [100000.01, 100000.04, 100000.02, 100000.07, 100000.05]
        oracle_mean, oracle_var = decimal_variance_oracle(series, sample=False)
        snap = self.svc.summarize_series("ec_us_cm", series, sample=False)

        self.assertGreater(snap.variance, 0.0)
        self.assertTrue(math.isfinite(snap.stddev))
        self.assertAlmostEqual(snap.mean, oracle_mean, places=9)
        self.assertAlmostEqual(snap.variance, oracle_var, places=10)

    def test_constant_frozen_sensor_avoids_div_zero(self) -> None:
        frozen_sdi = [2.6, 2.6, 2.6, 2.6, 2.6]
        snap = self.svc.summarize_series("sdi15", frozen_sdi)

        self.assertTrue(snap.is_zero_variance)
        self.assertEqual(snap.variance, 0.0)
        self.assertAlmostEqual(snap.stddev, math.sqrt(1e-8), places=12)
        self.assertEqual(snap.z_score, 0.0)
        self.assertTrue(math.isfinite(snap.z_score))

    def test_chan_parallel_merge_matches_single_pass(self) -> None:
        full_series = [1140.2, 1155.8, 1148.4, 1162.1, 1170.9, 1185.0, 1179.3]
        left = WelfordAccumulator()
        right = WelfordAccumulator()
        for val in full_series[:3]:
            self.svc.update(left, val)
        for val in full_series[3:]:
            self.svc.update(right, val)

        merged = self.svc.merge_accumulators(left, right)
        oracle_mean, oracle_var = decimal_variance_oracle(full_series, sample=False)
        self.assertEqual(merged.count, len(full_series))
        self.assertAlmostEqual(merged.mean, oracle_mean, places=10)
        self.assertAlmostEqual(merged.m2 / merged.count, oracle_var, places=10)

    def test_empty_and_single_point_series_safe(self) -> None:
        empty_snap = self.svc.summarize_series("tmp_kpa", [])
        single_snap = self.svc.summarize_series("tmp_kpa", [1180.0])

        self.assertEqual(empty_snap.count, 0)
        self.assertTrue(empty_snap.is_zero_variance)
        self.assertEqual(empty_snap.z_score, 0.0)
        self.assertEqual(single_snap.count, 1)
        self.assertTrue(single_snap.is_zero_variance)
        self.assertEqual(single_snap.z_score, 0.0)

    def test_nonfinite_observation_rejected(self) -> None:
        acc = WelfordAccumulator()
        with self.assertRaises(ValueError):
            self.svc.update(acc, float("inf"))

    def test_rack_bundle_flags_only_frozen_channels(self) -> None:
        bundle = self.svc.summarize_rack_channels(
            rack_id="RO-TRAIN-A1",
            tmp_series=[1140.0, 1152.0, 1168.0],
            sdi_series=[2.6, 2.6, 2.6],
            ec_series=[51820.0, 51860.0, 51910.0],
            recovery_series=[45.0, 45.0, 45.0],
        )
        self.assertEqual(bundle.frozen_channels, ("sdi15", "recovery_pct"))


if __name__ == "__main__":
    unittest.main()
