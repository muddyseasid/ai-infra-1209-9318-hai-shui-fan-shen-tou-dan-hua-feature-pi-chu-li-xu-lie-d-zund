"""Unit tests for membrane_schema_bridge unit alignment, Tarjan cycle checks, and caching."""

from __future__ import annotations

import unittest

from desal_ro_feats.membrane_schema_bridge import (
    FeatureDagSpec,
    FeatureGraphCycleError,
    MembraneSchemaBridgeService,
    RawMembraneSample,
    SchemaBridgeConfig,
    UnknownSchemaVersionError,
)


def _sample(schema_rev: str, tmp_val: float, recovery_val: float, ec_val: float) -> RawMembraneSample:
    return RawMembraneSample(
        event_id=f"ev-{schema_rev}",
        rack_id="RO-TRAIN-A1",
        event_ts="2026-12-07T05:50:00Z",
        schema_rev=schema_rev,
        tmp_val=tmp_val,
        recovery_val=recovery_val,
        ec_val=ec_val,
        sdi15=3.0,
        temp_c=25.0,
        permeate_flux_lmh=14.5,
        turbidity_effective_ntu=12.0,
    )


class TestMembraneSchemaBridge(unittest.TestCase):
    def setUp(self) -> None:
        self.config = SchemaBridgeConfig(
            contract_version=3,
            config_hash="hash_v3_initial",
            compaction_factor=1.035,
        )
        self.bridge = MembraneSchemaBridgeService(self.config)

    def test_v1_v2_v3_unit_bridging_equivalence(self) -> None:
        f_v1 = self.bridge.bridge_sample(_sample("v1_legacy_bar", tmp_val=12.0, recovery_val=0.45, ec_val=50.0))
        f_v2 = self.bridge.bridge_sample(_sample("v2_kpi_kpa", tmp_val=1200.0, recovery_val=45.0, ec_val=50000.0))
        f_v3 = self.bridge.bridge_sample(_sample("v3_fouling_comp", tmp_val=1242.0, recovery_val=45.0, ec_val=50000.0))

        self.assertAlmostEqual(f_v1.tmp_kpa, 1200.0, places=6)
        self.assertAlmostEqual(f_v2.tmp_kpa, 1200.0, places=6)
        self.assertAlmostEqual(f_v3.tmp_kpa, 1200.0, places=6)
        self.assertAlmostEqual(f_v1.recovery_pct, f_v2.recovery_pct, places=6)
        self.assertAlmostEqual(f_v1.ec_us_cm, f_v2.ec_us_cm, places=6)

    def test_tarjan_detects_three_node_cycle_with_path(self) -> None:
        cyclic = FeatureDagSpec.from_mapping(
            {
                "tmp_kpa_norm": ["dosing_priority_signal"],
                "fouling_resistance_index": ["tmp_kpa_norm"],
                "dosing_priority_signal": ["fouling_resistance_index"],
            }
        )
        with self.assertRaises(FeatureGraphCycleError) as ctx:
            MembraneSchemaBridgeService.validate_and_toposort(cyclic)
        self.assertGreaterEqual(len(ctx.exception.cycle_path), 3)
        self.assertEqual(ctx.exception.cycle_path[0], ctx.exception.cycle_path[-1])

    def test_self_loop_rejected_with_cycle_error(self) -> None:
        self_loop = FeatureDagSpec.from_mapping({"osmotic_margin_kpa": ["osmotic_margin_kpa"]})
        with self.assertRaises(FeatureGraphCycleError) as ctx:
            MembraneSchemaBridgeService.validate_and_toposort(self_loop)
        self.assertEqual(ctx.exception.cycle_path, ["osmotic_margin_kpa", "osmotic_margin_kpa"])

    def test_topological_eval_order_respects_dependencies(self) -> None:
        order = self.bridge._eval_order
        self.assertLess(order.index("ec_us_cm_norm"), order.index("osmotic_margin_kpa"))
        self.assertLess(order.index("osmotic_margin_kpa"), order.index("specific_flux_lmh_bar"))
        self.assertLess(order.index("specific_flux_lmh_bar"), order.index("fouling_resistance_index"))
        self.assertLess(order.index("fouling_resistance_index"), order.index("dosing_priority_signal"))

    def test_cache_invalidated_when_config_hash_changes(self) -> None:
        s = _sample("v3_fouling_comp", tmp_val=1242.0, recovery_val=45.0, ec_val=50000.0)
        first = self.bridge.bridge_sample(s)
        second = self.bridge.bridge_sample(s)
        self.assertEqual(self.bridge.cache_hits, 1)
        self.assertEqual(first.tmp_kpa, second.tmp_kpa)

        rotated = self.bridge.update_config(
            SchemaBridgeConfig(
                contract_version=4,
                config_hash="hash_v4_rotated",
                compaction_factor=1.08,
            )
        )
        self.assertTrue(rotated)
        self.assertEqual(self.bridge.invalidation_count, 1)
        recomputed = self.bridge.bridge_sample(s)
        self.assertEqual(recomputed.contract_version, 4)
        self.assertEqual(recomputed.config_hash, "hash_v4_rotated")
        self.assertNotAlmostEqual(recomputed.tmp_kpa, first.tmp_kpa, places=3)

    def test_unknown_schema_version_raises(self) -> None:
        bad = _sample("v99_unknown", tmp_val=1200.0, recovery_val=45.0, ec_val=50000.0)
        with self.assertRaises(UnknownSchemaVersionError):
            self.bridge.bridge_sample(bad)


if __name__ == "__main__":
    unittest.main()
