"""Unit tests for turbidity_outage_fallback 3-tier chain, calibration, and OOD gate."""

from __future__ import annotations

import math
import unittest

from desal_ro_feats.turbidity_outage_fallback import (
    TIER1_ONLINE_NEPHELO,
    TIER2_UF_PERMEATE_PROXY,
    TIER3_TIDAL_BASELINE,
    TurbidityOutageFallbackService,
    TurbidityOutagePolicy,
    TurbidityProbeInput,
    shifted_logsumexp,
)


def _probe(
    event_id: str = "ev-1",
    intake_ntu: float | None = 15.0,
    intake_status: str = "ONLINE",
    intake_ts: str | None = "2026-12-07T05:59:30Z",
    uf_permeate_ntu: float | None = 1.1,
    uf_status: str = "ONLINE",
    sdi15: float = 3.0,
    tmp_kpa_est: float = 1180.0,
    tidal_phase: str = "spring_ebb",
    season: str = "monsoon",
) -> TurbidityProbeInput:
    return TurbidityProbeInput(
        event_id=event_id,
        rack_id="RO-TRAIN-A1",
        decision_ts="2026-12-07T06:00:00Z",
        tidal_phase=tidal_phase,
        season=season,
        intake_ntu=intake_ntu,
        intake_status=intake_status,
        intake_ts=intake_ts,
        uf_permeate_ntu=uf_permeate_ntu,
        uf_status=uf_status,
        sdi15=sdi15,
        tmp_kpa_est=tmp_kpa_est,
    )


class TestTurbidityOutageFallback(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = TurbidityOutageFallbackService(TurbidityOutagePolicy(config_hash="cfg_v3"))

    def test_tier1_online_nephelometer_selected_when_fresh(self) -> None:
        res = self.svc.resolve(_probe(intake_ntu=16.5, intake_status="ONLINE"))
        self.assertEqual(res.tier, TIER1_ONLINE_NEPHELO)
        self.assertAlmostEqual(res.effective_ntu, 16.5, places=6)
        self.assertFalse(res.ood_rejected)

    def test_tier2_uf_proxy_engaged_when_intake_outage_or_stale(self) -> None:
        res_outage = self.svc.resolve(_probe(event_id="ev-out", intake_ntu=None, intake_status="OUTAGE", uf_permeate_ntu=1.2))
        self.assertEqual(res_outage.tier, TIER2_UF_PERMEATE_PROXY)
        self.assertAlmostEqual(res_outage.effective_ntu, 12.5 * 1.2 + 0.18, places=6)

        res_stale = self.svc.resolve(
            _probe(event_id="ev-stale", intake_ntu=14.0, intake_ts="2026-12-07T05:50:00Z", uf_permeate_ntu=0.8)
        )
        self.assertEqual(res_stale.tier, TIER2_UF_PERMEATE_PROXY)
        self.assertAlmostEqual(res_stale.effective_ntu, 12.5 * 0.8 + 0.18, places=6)

    def test_tier3_tidal_season_baseline_when_both_analyzers_down(self) -> None:
        res = self.svc.resolve(
            _probe(
                event_id="ev-t3",
                intake_ntu=None,
                intake_status="OUTAGE",
                uf_permeate_ntu=None,
                uf_status="FAULT",
                tidal_phase="spring_ebb",
                season="monsoon",
            )
        )
        self.assertEqual(res.tier, TIER3_TIDAL_BASELINE)
        self.assertAlmostEqual(res.effective_ntu, 22.7, places=6)

    def test_ood_excursion_rejected_and_confidence_clamped(self) -> None:
        res = self.svc.resolve(
            _probe(
                event_id="ev-ood",
                intake_ntu=192.0,
                sdi15=6.4,
                tmp_kpa_est=1980.0,
            )
        )
        self.assertTrue(res.ood_rejected)
        self.assertIsNotNone(res.ood_reason)
        self.assertIn("TURB_OOD_EXCURSION", res.ood_reason or "")
        self.assertLessEqual(res.calibrated_fouling_prob, 0.5)

    def test_shifted_logsumexp_handles_extreme_logits(self) -> None:
        val = shifted_logsumexp([500.0, 499.0, -500.0])
        self.assertTrue(math.isfinite(val))
        self.assertAlmostEqual(val, 500.0 + math.log(1.0 + math.exp(-1.0)), places=9)

    def test_policy_rotation_invalidates_cached_resolution(self) -> None:
        p = _probe(event_id="ev-rot", intake_ntu=None, intake_status="OUTAGE", uf_permeate_ntu=1.0)
        r1 = self.svc.resolve(p)
        changed = self.svc.update_policy(
            TurbidityOutagePolicy(config_hash="cfg_v4", uf_proxy_gain=15.0, uf_proxy_bias=0.5)
        )
        self.assertTrue(changed)
        self.assertEqual(self.svc.invalidation_count, 1)
        r2 = self.svc.resolve(p)
        self.assertEqual(r2.config_hash, "cfg_v4")
        self.assertAlmostEqual(r2.effective_ntu, 15.5, places=6)
        self.assertNotAlmostEqual(r1.effective_ntu, r2.effective_ntu, places=3)


if __name__ == "__main__":
    unittest.main()
