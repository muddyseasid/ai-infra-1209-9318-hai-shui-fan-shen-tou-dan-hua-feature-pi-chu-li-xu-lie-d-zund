"""Optimistic-lock SWRO contract upgrade/rollback vault with invalidation broadcast."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from typing import Callable

from desal_ro_feats.desal_db import ContractRow, DesalVaultStorage

from .contracts import (
    ConfigInvalidationEvent,
    ContractParameters,
    ContractSnapshot,
    ContractUpgradeRequest,
)


def compute_config_hash(
    contract_id: str,
    schema_rev: str,
    parameters: ContractParameters,
) -> str:
    """Compute canonical SHA-256 fingerprint over contract schema and numerical params."""
    canonical = json.dumps(
        {
            "contract_id": contract_id,
            "schema_rev": schema_rev,
            "parameters": parameters.to_dict(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class DesalContractVaultService:
    """Manages versioned SWRO contracts with optimistic concurrency and cache invalidation."""

    def __init__(self, storage: DesalVaultStorage) -> None:
        self.storage = storage
        self._subscribers: list[tuple[str, Callable[[ContractSnapshot, ConfigInvalidationEvent], None]]] = []

    def register_invalidation_listener(
        self,
        name: str,
        callback: Callable[[ContractSnapshot, ConfigInvalidationEvent], None],
    ) -> None:
        """Subscribe a downstream module to contract version and config_hash updates."""
        self._subscribers.append((name, callback))

    def seed_default_contract(
        self,
        contract_id: str,
        version: int,
        schema_rev: str,
        effective_from_utc: str,
        parameters: ContractParameters,
    ) -> ContractSnapshot:
        """Initialize the baseline contract if absent, returning the active snapshot."""
        parameters.validate()
        cfg_hash = compute_config_hash(contract_id, schema_rev, parameters)
        now_iso = _utc_now_iso()
        row = ContractRow(
            contract_id=contract_id,
            version=version,
            schema_rev=schema_rev,
            config_hash=cfg_hash,
            effective_from_utc=effective_from_utc,
            status="ACTIVE",
            payload_json=json.dumps(parameters.to_dict(), sort_keys=True),
            updated_at_utc=now_iso,
        )
        persisted = self.storage.seed_contract_if_absent(row)
        return self._row_to_snapshot(persisted)

    def get_active_contract(self, contract_id: str) -> ContractSnapshot:
        """Read currently active contract snapshot."""
        return self._row_to_snapshot(self.storage.get_active_contract(contract_id))

    def list_revisions(self, contract_id: str) -> list[ContractSnapshot]:
        """List all persisted revisions for a contract ID."""
        return [self._row_to_snapshot(r) for r in self.storage.list_contract_revisions(contract_id)]

    def upgrade_contract(
        self,
        request: ContractUpgradeRequest,
    ) -> tuple[ContractSnapshot, ConfigInvalidationEvent]:
        """Atomically publish version N+1 if active version matches expected_version."""
        request.parameters.validate()
        current = self.get_active_contract(request.contract_id)
        next_version = request.expected_version + 1
        new_hash = compute_config_hash(
            request.contract_id,
            request.new_schema_rev,
            request.parameters,
        )
        now_iso = _utc_now_iso()
        new_row = ContractRow(
            contract_id=request.contract_id,
            version=next_version,
            schema_rev=request.new_schema_rev,
            config_hash=new_hash,
            effective_from_utc=request.effective_from_utc,
            status="ACTIVE",
            payload_json=json.dumps(request.parameters.to_dict(), sort_keys=True),
            updated_at_utc=now_iso,
        )
        swapped = self.storage.compare_and_swap_contract(
            contract_id=request.contract_id,
            expected_version=request.expected_version,
            new_row=new_row,
        )
        snapshot = self._row_to_snapshot(swapped)
        event = self._broadcast(
            snapshot=snapshot,
            prev_version=current.version,
            prev_hash=current.config_hash,
            action="UPGRADE",
        )
        return snapshot, event

    def rollback_contract(
        self,
        contract_id: str,
        expected_version: int,
        target_version: int,
    ) -> tuple[ContractSnapshot, ConfigInvalidationEvent]:
        """Atomically roll back active contract parameters to an earlier revision as version N+1."""
        current = self.get_active_contract(contract_id)
        target_row = self.storage.get_contract_revision(contract_id, target_version)
        target_params = ContractParameters.from_dict(json.loads(target_row.payload_json))
        next_version = expected_version + 1
        now_iso = _utc_now_iso()
        new_row = ContractRow(
            contract_id=contract_id,
            version=next_version,
            schema_rev=target_row.schema_rev,
            config_hash=target_row.config_hash,
            effective_from_utc=now_iso,
            status=f"ROLLBACK_TO_V{target_version}",
            payload_json=target_row.payload_json,
            updated_at_utc=now_iso,
        )
        swapped = self.storage.compare_and_swap_contract(
            contract_id=contract_id,
            expected_version=expected_version,
            new_row=new_row,
        )
        snapshot = self._row_to_snapshot(swapped)
        event = self._broadcast(
            snapshot=snapshot,
            prev_version=current.version,
            prev_hash=current.config_hash,
            action=f"ROLLBACK_TO_V{target_version}",
        )
        return snapshot, event

    def _broadcast(
        self,
        snapshot: ContractSnapshot,
        prev_version: int,
        prev_hash: str,
        action: str,
    ) -> ConfigInvalidationEvent:
        names = tuple(name for name, _ in self._subscribers)
        event = ConfigInvalidationEvent(
            contract_id=snapshot.contract_id,
            previous_version=prev_version,
            new_version=snapshot.version,
            previous_config_hash=prev_hash,
            new_config_hash=snapshot.config_hash,
            action=action,
            notified_subscribers=names,
        )
        for _, callback in self._subscribers:
            callback(snapshot, event)
        return event

    @staticmethod
    def _row_to_snapshot(row: ContractRow) -> ContractSnapshot:
        params = ContractParameters.from_dict(json.loads(row.payload_json))
        return ContractSnapshot(
            contract_id=row.contract_id,
            version=row.version,
            schema_rev=row.schema_rev,
            config_hash=row.config_hash,
            effective_from_utc=row.effective_from_utc,
            status=row.status,
            parameters=params,
            updated_at_utc=row.updated_at_utc,
        )
