"""Unit tests for permeate_feat_audit hash chaining, tamper detection, and atomic export."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from desal_ro_feats.desal_db import AuditLedgerRow, DesalVaultStorage
from desal_ro_feats.permeate_feat_audit import (
    AuditAppendRequest,
    GENESIS_HASH,
    PermeateFeatAuditService,
)


class TestPermeateFeatAudit(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "audit.sqlite"
        self.storage = DesalVaultStorage(self.db_path)
        self.ledger = PermeateFeatAuditService(self.storage, active_config_hash="cfg_h1")

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _append_sample(self, rack_id: str = "RO-A1", dose: float = 2.4, cfg: str = "cfg_h1") -> AuditLedgerRow:
        return self.ledger.append_record(
            AuditAppendRequest(
                rack_id=rack_id,
                decision_ts="2026-12-07T06:00:00Z",
                contract_version=3,
                config_hash=cfg,
                fallback_tier="TIER1_ONLINE_NEPHELO",
                dose_mg_l=dose,
                frame_digest="abc123",
                metadata={"valid_steps": 4},
            )
        )

    def test_hash_chain_links_from_genesis_and_verifies(self) -> None:
        r1 = self._append_sample("RO-A1", 2.1)
        r2 = self._append_sample("RO-B2", 2.6)
        self.assertEqual(r1.prev_hash, GENESIS_HASH)
        self.assertEqual(r2.prev_hash, r1.entry_hash)

        res = self.ledger.verify_chain()
        self.assertTrue(res.valid)
        self.assertEqual(res.total_entries, 2)
        self.assertEqual(res.head_hash, r2.entry_hash)

    def test_tampered_dose_detected_with_broken_seq(self) -> None:
        self._append_sample("RO-A1", 2.1)
        self._append_sample("RO-B2", 2.6)
        rows = self.storage.list_audit_rows()
        tampered = AuditLedgerRow(
            seq_id=rows[1].seq_id,
            rack_id=rows[1].rack_id,
            decision_ts=rows[1].decision_ts,
            contract_version=rows[1].contract_version,
            config_hash=rows[1].config_hash,
            fallback_tier=rows[1].fallback_tier,
            dose_mg_l=9.99,
            frame_digest=rows[1].frame_digest,
            prev_hash=rows[1].prev_hash,
            entry_hash=rows[1].entry_hash,
            payload_json=rows[1].payload_json,
        )
        res = self.ledger.verify_chain([rows[0], tampered])
        self.assertFalse(res.valid)
        self.assertEqual(res.broken_seq_id, 2)
        self.assertEqual(res.reason_code, "ERR_LEDGER_ENTRY_TAMPERED")

    def test_broken_prev_hash_link_detected(self) -> None:
        self._append_sample("RO-A1", 2.1)
        self._append_sample("RO-B2", 2.6)
        rows = self.storage.list_audit_rows()
        broken = AuditLedgerRow(
            seq_id=rows[1].seq_id,
            rack_id=rows[1].rack_id,
            decision_ts=rows[1].decision_ts,
            contract_version=rows[1].contract_version,
            config_hash=rows[1].config_hash,
            fallback_tier=rows[1].fallback_tier,
            dose_mg_l=rows[1].dose_mg_l,
            frame_digest=rows[1].frame_digest,
            prev_hash="deadbeef" * 8,
            entry_hash=rows[1].entry_hash,
            payload_json=rows[1].payload_json,
        )
        res = self.ledger.verify_chain([rows[0], broken])
        self.assertFalse(res.valid)
        self.assertEqual(res.reason_code, "ERR_LEDGER_PREV_HASH_MISMATCH")

    def test_config_hash_rotation_invalidates_epoch_summary_cache(self) -> None:
        self._append_sample("RO-A1", 2.1, cfg="cfg_h1")
        s1 = self.ledger.summarize_epoch()
        self.assertEqual(s1.epoch_records, 1)

        rotated = self.ledger.rotate_config_hash("cfg_h2")
        self.assertTrue(rotated)
        self.assertEqual(self.ledger.invalidation_count, 1)
        self._append_sample("RO-C3", 2.9, cfg="cfg_h2")
        s2 = self.ledger.summarize_epoch()
        self.assertEqual(s2.active_config_hash, "cfg_h2")
        self.assertEqual(s2.total_records, 2)
        self.assertEqual(s2.epoch_records, 1)

    def test_atomic_export_writes_valid_json_bundle(self) -> None:
        self._append_sample("RO-A1", 2.4)
        out_path = Path(self._tmpdir.name) / "exports" / "audit_bundle.json"
        info = self.ledger.export_ledger_atomic(out_path)
        self.assertTrue(out_path.is_file())
        self.assertEqual(info["count"], 1)
        loaded = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertTrue(loaded["verification"]["valid"])
        self.assertEqual(len(loaded["entries"]), 1)

    def test_empty_ledger_verifies_at_genesis(self) -> None:
        res = self.ledger.verify_chain()
        self.assertTrue(res.valid)
        self.assertEqual(res.total_entries, 0)
        self.assertEqual(res.head_hash, GENESIS_HASH)


if __name__ == "__main__":
    unittest.main()
