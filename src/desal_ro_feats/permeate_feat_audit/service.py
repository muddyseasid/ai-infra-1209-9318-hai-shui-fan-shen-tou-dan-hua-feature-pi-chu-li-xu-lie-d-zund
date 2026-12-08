"""SHA-256 hash-chained feature audit ledger with tamper checks and atomic JSON export."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Sequence

from desal_ro_feats.desal_db import AuditLedgerRow, DesalVaultStorage

from .contracts import (
    AuditAppendRequest,
    ChainVerificationResult,
    GENESIS_HASH,
    LedgerEpochSummary,
)


def compute_entry_hash(
    seq_id: int,
    rack_id: str,
    decision_ts: str,
    contract_version: int,
    config_hash: str,
    fallback_tier: str,
    dose_mg_l: float,
    frame_digest: str,
    prev_hash: str,
    payload_json: str,
) -> str:
    """Compute canonical SHA-256 digest linking an audit record to prev_hash."""
    canonical = json.dumps(
        {
            "seq_id": seq_id,
            "rack_id": rack_id,
            "decision_ts": decision_ts,
            "contract_version": contract_version,
            "config_hash": config_hash,
            "fallback_tier": fallback_tier,
            "dose_mg_l": round(dose_mg_l, 6),
            "frame_digest": frame_digest,
            "prev_hash": prev_hash,
            "payload_json": payload_json,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class PermeateFeatAuditService:
    """Append-only hash-chained ledger tracking SWRO dosing feature provenance."""

    def __init__(self, storage: DesalVaultStorage, active_config_hash: str = "default") -> None:
        self.storage = storage
        self.active_config_hash = active_config_hash
        self._cached_summary: LedgerEpochSummary | None = None
        self.invalidation_count = 0

    def rotate_config_hash(self, new_config_hash: str) -> bool:
        """Invalidate cached epoch summary when active contract config_hash changes."""
        if new_config_hash != self.active_config_hash:
            self.active_config_hash = new_config_hash
            self._cached_summary = None
            self.invalidation_count += 1
            return True
        return False

    def append_record(self, req: AuditAppendRequest) -> AuditLedgerRow:
        """Append a newly computed dosing frame record chained onto the ledger head."""
        existing = self.storage.list_audit_rows()
        if existing:
            last = existing[-1]
            seq_id = last.seq_id + 1
            prev_hash = last.entry_hash
        else:
            seq_id = 1
            prev_hash = GENESIS_HASH

        payload_json = json.dumps(req.metadata, sort_keys=True, separators=(",", ":"))
        entry_hash = compute_entry_hash(
            seq_id=seq_id,
            rack_id=req.rack_id,
            decision_ts=req.decision_ts,
            contract_version=req.contract_version,
            config_hash=req.config_hash,
            fallback_tier=req.fallback_tier,
            dose_mg_l=req.dose_mg_l,
            frame_digest=req.frame_digest,
            prev_hash=prev_hash,
            payload_json=payload_json,
        )
        row = AuditLedgerRow(
            seq_id=seq_id,
            rack_id=req.rack_id,
            decision_ts=req.decision_ts,
            contract_version=req.contract_version,
            config_hash=req.config_hash,
            fallback_tier=req.fallback_tier,
            dose_mg_l=req.dose_mg_l,
            frame_digest=req.frame_digest,
            prev_hash=prev_hash,
            entry_hash=entry_hash,
            payload_json=payload_json,
        )
        self.storage.append_audit_row(row)
        self._cached_summary = None
        return row

    def verify_chain(self, rows: Sequence[AuditLedgerRow] | None = None) -> ChainVerificationResult:
        """Verify prev_hash linkage and recomputed SHA-256 digest across all ledger rows."""
        entries = list(rows) if rows is not None else self.storage.list_audit_rows()
        if not entries:
            return ChainVerificationResult(
                valid=True,
                total_entries=0,
                head_hash=GENESIS_HASH,
            )

        expected_prev = GENESIS_HASH
        for idx, row in enumerate(entries, start=1):
            if row.seq_id != idx:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(entries),
                    head_hash=entries[-1].entry_hash,
                    broken_seq_id=row.seq_id,
                    reason_code="ERR_LEDGER_SEQ_GAP",
                    detail=f"expected seq_id={idx}, got {row.seq_id}",
                )
            if row.prev_hash != expected_prev:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(entries),
                    head_hash=entries[-1].entry_hash,
                    broken_seq_id=row.seq_id,
                    reason_code="ERR_LEDGER_PREV_HASH_MISMATCH",
                    detail=f"seq_id={row.seq_id} prev_hash does not match predecessor",
                )
            recomputed = compute_entry_hash(
                seq_id=row.seq_id,
                rack_id=row.rack_id,
                decision_ts=row.decision_ts,
                contract_version=row.contract_version,
                config_hash=row.config_hash,
                fallback_tier=row.fallback_tier,
                dose_mg_l=row.dose_mg_l,
                frame_digest=row.frame_digest,
                prev_hash=row.prev_hash,
                payload_json=row.payload_json,
            )
            if recomputed != row.entry_hash:
                return ChainVerificationResult(
                    valid=False,
                    total_entries=len(entries),
                    head_hash=entries[-1].entry_hash,
                    broken_seq_id=row.seq_id,
                    reason_code="ERR_LEDGER_ENTRY_TAMPERED",
                    detail=f"seq_id={row.seq_id} entry_hash mismatch",
                )
            expected_prev = row.entry_hash

        return ChainVerificationResult(
            valid=True,
            total_entries=len(entries),
            head_hash=expected_prev,
        )

    def summarize_epoch(self) -> LedgerEpochSummary:
        """Compute or return cached audit summary anchored to active_config_hash."""
        if self._cached_summary is not None:
            return self._cached_summary

        entries = self.storage.list_audit_rows()
        ver = self.verify_chain(entries)
        tier_counts: dict[str, int] = {}
        epoch_count = 0
        for row in entries:
            if row.config_hash == self.active_config_hash:
                epoch_count += 1
                tier_counts[row.fallback_tier] = tier_counts.get(row.fallback_tier, 0) + 1
        summary = LedgerEpochSummary(
            active_config_hash=self.active_config_hash,
            total_records=len(entries),
            epoch_records=epoch_count,
            tier_counts=tier_counts,
            head_hash=ver.head_hash,
            chain_valid=ver.valid,
        )
        self._cached_summary = summary
        return summary

    def export_ledger_atomic(self, target_path: str | Path) -> dict[str, Any]:
        """Atomically export the verified ledger and epoch summary as JSON."""
        entries = self.storage.list_audit_rows()
        verification = self.verify_chain(entries)
        summary = self.summarize_epoch()
        bundle = {
            "active_config_hash": self.active_config_hash,
            "verification": verification.to_dict(),
            "epoch_summary": summary.to_dict(),
            "entries": [
                {
                    "seq_id": r.seq_id,
                    "rack_id": r.rack_id,
                    "decision_ts": r.decision_ts,
                    "contract_version": r.contract_version,
                    "config_hash": r.config_hash,
                    "fallback_tier": r.fallback_tier,
                    "dose_mg_l": round(r.dose_mg_l, 6),
                    "frame_digest": r.frame_digest,
                    "prev_hash": r.prev_hash,
                    "entry_hash": r.entry_hash,
                    "metadata": json.loads(r.payload_json),
                }
                for r in entries
            ],
        }
        dest = self.storage.write_atomic_json(target_path, bundle)
        return {"export_path": str(dest), "verification": verification.to_dict(), "count": len(entries)}
