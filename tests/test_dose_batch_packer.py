"""Unit tests for dose_batch_packer batch invariance and masked scoring."""

from __future__ import annotations

import unittest

from desal_ro_feats.dose_batch_packer import (
    BatchPackConfig,
    DoseBatchPackerService,
    RackFeatureSequence,
    RackStepFeatures,
)


def _seq(rack_id: str, count: int, base_tmp: float = 1140.0, ood: bool = False) -> RackFeatureSequence:
    steps = tuple(
        RackStepFeatures(
            event_id=f"{rack_id}-ev-{i}",
            event_ts=f"2026-12-07T05:{10 + i:02d}:00Z",
            tmp_kpa=base_tmp + i * 12.0,
            sdi15=2.8 + i * 0.08,
            ec_us_cm=51200.0 + i * 35.0,
            turbidity_effective_ntu=14.0 + i * 0.5,
            fouling_resistance_index=0.62 + i * 0.03,
            osmotic_margin_kpa=680.0 + i * 8.0,
        )
        for i in range(count)
    )
    return RackFeatureSequence(rack_id=rack_id, steps=steps, ood_rejected=ood)


class TestDoseBatchPacker(unittest.TestCase):
    def setUp(self) -> None:
        self.svc = DoseBatchPackerService(BatchPackConfig())

    def test_batch_invariance_batch1_equals_mixed_padded_batch_n(self) -> None:
        seq_short = _seq("RO-SHORT", count=2, base_tmp=1130.0)
        seq_long = _seq("RO-LONG", count=9, base_tmp=1380.0)
        seq_mid = _seq("RO-MID", count=5, base_tmp=1210.0)

        solo_short = self.svc.pack_and_score([seq_short])[0]
        solo_mid = self.svc.pack_and_score([seq_mid])[0]

        batched = self.svc.pack_and_score([seq_short, seq_long, seq_mid])
        self.assertEqual(len(batched), 3)

        self.assertAlmostEqual(solo_short.recommended_dose_mg_l, batched[0].recommended_dose_mg_l, places=12)
        self.assertAlmostEqual(solo_short.raw_score_logit, batched[0].raw_score_logit, places=12)
        self.assertAlmostEqual(solo_short.ema_fouling_index, batched[0].ema_fouling_index, places=12)
        self.assertEqual(solo_short.frame_digest, batched[0].frame_digest)

        self.assertAlmostEqual(solo_mid.recommended_dose_mg_l, batched[2].recommended_dose_mg_l, places=12)
        self.assertEqual(solo_mid.frame_digest, batched[2].frame_digest)

    def test_pack_batch_masks_zero_padding_positions(self) -> None:
        packed = self.svc.pack_batch([_seq("R1", 2), _seq("R2", 5)])
        self.assertEqual(packed.max_len, 5)
        self.assertEqual(packed.valid_mask[0], (1, 1, 0, 0, 0))
        self.assertEqual(packed.valid_mask[1], (1, 1, 1, 1, 1))
        self.assertEqual(packed.tensor[0][4], (0.0,) * packed.feature_dim)

    def test_empty_sequence_returns_base_dose_safely(self) -> None:
        empty_seq = RackFeatureSequence(rack_id="RO-EMPTY", steps=())
        score = self.svc.pack_and_score([empty_seq])[0]
        self.assertEqual(score.valid_steps, 0)
        self.assertAlmostEqual(score.recommended_dose_mg_l, self.svc.config.base_dose_mg_l, places=9)

    def test_ood_flag_clamps_recommended_dose(self) -> None:
        extreme = _seq("RO-OOD", count=4, base_tmp=2600.0, ood=True)
        score = self.svc.pack_and_score([extreme])[0]
        self.assertTrue(score.ood_clamped)
        self.assertLessEqual(score.recommended_dose_mg_l, self.svc.config.ood_clamp_dose_mg_l)

    def test_single_step_sequence_zero_zscore_no_div0(self) -> None:
        single = _seq("RO-ONE", count=1, base_tmp=1200.0)
        score = self.svc.pack_and_score([single])[0]
        self.assertEqual(score.tmp_z_latest, 0.0)
        self.assertEqual(score.sdi_z_latest, 0.0)
        self.assertEqual(score.ec_z_latest, 0.0)

    def test_empty_batch_returns_empty_list(self) -> None:
        packed = self.svc.pack_batch([])
        self.assertEqual(packed.max_len, 0)
        self.assertEqual(self.svc.score_packed_batch(packed), [])


if __name__ == "__main__":
    unittest.main()
