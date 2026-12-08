"""Unit tests for desal_contract_vault optimistic locking, rollback, and invalidation."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from desal_ro_feats.desal_contract_vault import (
    ContractParameters,
    ContractUpgradeRequest,
    DesalContractVaultService,
    compute_config_hash,
)
from desal_ro_feats.desal_db import DesalVaultStorage, StaleContractVersionError


class TestDesalContractVault(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "vault.sqlite"
        self.storage = DesalVaultStorage(self.db_path)
        self.vault = DesalContractVaultService(self.storage)
        self.base_params = ContractParameters()
        self.seed = self.vault.seed_default_contract(
            contract_id="ro_dosing",
            version=1,
            schema_rev="v2_kpi_kpa",
            effective_from_utc="2026-12-01T00:00:00Z",
            parameters=self.base_params,
        )

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_upgrade_advances_version_and_changes_config_hash(self) -> None:
        new_params = ContractParameters(compaction_factor=1.06, uf_proxy_gain=13.5)
        snap, event = self.vault.upgrade_contract(
            ContractUpgradeRequest(
                contract_id="ro_dosing",
                expected_version=1,
                new_schema_rev="v3_fouling_comp",
                effective_from_utc="2026-12-07T06:00:00Z",
                parameters=new_params,
            )
        )
        self.assertEqual(snap.version, 2)
        self.assertNotEqual(snap.config_hash, self.seed.config_hash)
        self.assertEqual(event.previous_version, 1)
        self.assertEqual(event.new_version, 2)

    def test_stale_commit_rejected_by_optimistic_lock(self) -> None:
        new_params = ContractParameters(compaction_factor=1.05)
        self.vault.upgrade_contract(
            ContractUpgradeRequest(
                contract_id="ro_dosing",
                expected_version=1,
                new_schema_rev="v3_fouling_comp",
                effective_from_utc="2026-12-07T06:00:00Z",
                parameters=new_params,
            )
        )
        with self.assertRaises(StaleContractVersionError) as ctx:
            self.vault.upgrade_contract(
                ContractUpgradeRequest(
                    contract_id="ro_dosing",
                    expected_version=1,
                    new_schema_rev="v3_fouling_comp",
                    effective_from_utc="2026-12-07T07:00:00Z",
                    parameters=ContractParameters(compaction_factor=1.09),
                )
            )
        self.assertEqual(ctx.exception.expected_version, 1)
        self.assertEqual(ctx.exception.actual_version, 2)

    def test_rollback_restores_prior_config_hash_with_monotonic_version(self) -> None:
        self.vault.upgrade_contract(
            ContractUpgradeRequest(
                contract_id="ro_dosing",
                expected_version=1,
                new_schema_rev="v3_fouling_comp",
                effective_from_utc="2026-12-07T06:00:00Z",
                parameters=ContractParameters(compaction_factor=1.08),
            )
        )
        rolled, event = self.vault.rollback_contract("ro_dosing", expected_version=2, target_version=1)
        self.assertEqual(rolled.version, 3)
        self.assertEqual(rolled.config_hash, self.seed.config_hash)
        self.assertEqual(event.action, "ROLLBACK_TO_V1")

    def test_invalidation_listeners_notified_on_mutation(self) -> None:
        observed: list[tuple[int, str]] = []
        self.vault.register_invalidation_listener("listener_a", lambda s, e: observed.append((s.version, e.new_config_hash)))
        self.vault.register_invalidation_listener("listener_b", lambda s, e: observed.append((s.version, e.action)))

        snap, event = self.vault.upgrade_contract(
            ContractUpgradeRequest(
                contract_id="ro_dosing",
                expected_version=1,
                new_schema_rev="v3_fouling_comp",
                effective_from_utc="2026-12-07T06:00:00Z",
                parameters=ContractParameters(uf_proxy_gain=14.0),
            )
        )
        self.assertEqual(event.notified_subscribers, ("listener_a", "listener_b"))
        self.assertEqual(observed[0], (2, snap.config_hash))
        self.assertEqual(observed[1], (2, "UPGRADE"))

    def test_seed_is_idempotent_on_restart(self) -> None:
        self.vault.upgrade_contract(
            ContractUpgradeRequest(
                contract_id="ro_dosing",
                expected_version=1,
                new_schema_rev="v3_fouling_comp",
                effective_from_utc="2026-12-07T06:00:00Z",
                parameters=ContractParameters(compaction_factor=1.07),
            )
        )
        reopened = DesalContractVaultService(DesalVaultStorage(self.db_path))
        snap = reopened.seed_default_contract(
            contract_id="ro_dosing",
            version=1,
            schema_rev="v2_kpi_kpa",
            effective_from_utc="2026-12-01T00:00:00Z",
            parameters=self.base_params,
        )
        self.assertEqual(snap.version, 2)

    def test_compute_config_hash_deterministic(self) -> None:
        h1 = compute_config_hash("c1", "v3", ContractParameters())
        h2 = compute_config_hash("c1", "v3", ContractParameters())
        h3 = compute_config_hash("c1", "v3", ContractParameters(recovery_target_pct=44.0))
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)


if __name__ == "__main__":
    unittest.main()
