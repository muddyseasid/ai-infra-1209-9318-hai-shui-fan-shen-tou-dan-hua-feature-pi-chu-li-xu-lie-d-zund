"""SQLite WAL storage engine with BEGIN IMMEDIATE optimistic locking and fallback."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any


class StaleContractVersionError(RuntimeError):
    """Raised when an optimistic-lock contract mutation sees an unexpected version."""

    def __init__(self, contract_id: str, expected_version: int, actual_version: int) -> None:
        self.contract_id = contract_id
        self.expected_version = expected_version
        self.actual_version = actual_version
        super().__init__(
            f"ERR_STALE_CONTRACT_VERSION: contract={contract_id} "
            f"expected={expected_version} actual={actual_version}"
        )


class ContractNotFoundError(KeyError):
    """Raised when the requested feature contract does not exist in storage."""


@dataclass(frozen=True)
class ContractRow:
    """Persisted feature contract snapshot."""

    contract_id: str
    version: int
    schema_rev: str
    config_hash: str
    effective_from_utc: str
    status: str
    payload_json: str
    updated_at_utc: str


@dataclass(frozen=True)
class AuditLedgerRow:
    """Persisted hash-chained audit record."""

    seq_id: int
    rack_id: str
    decision_ts: str
    contract_version: int
    config_hash: str
    fallback_tier: str
    dose_mg_l: float
    frame_digest: str
    prev_hash: str
    entry_hash: str
    payload_json: str


class DesalVaultStorage:
    """Durable WAL SQLite vault with automatic fallback when DB path is unwritable."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.backend_mode = "sqlite_wal"
        self.fallback_reason: str | None = None
        self._mem_contracts: dict[str, dict[int, ContractRow]] = {}
        self._mem_active: dict[str, int] = {}
        self._mem_audit: list[AuditLedgerRow] = []
        self._init_backend()

    def _init_backend(self) -> None:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = self._open_sqlite()
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=3000")
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS contract_heads (
                        contract_id TEXT PRIMARY KEY,
                        active_version INTEGER NOT NULL,
                        updated_at_utc TEXT NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS contract_revisions (
                        contract_id TEXT NOT NULL,
                        version INTEGER NOT NULL,
                        schema_rev TEXT NOT NULL,
                        config_hash TEXT NOT NULL,
                        effective_from_utc TEXT NOT NULL,
                        status TEXT NOT NULL,
                        payload_json TEXT NOT NULL,
                        updated_at_utc TEXT NOT NULL,
                        PRIMARY KEY (contract_id, version)
                    );
                    CREATE TABLE IF NOT EXISTS feature_audit_ledger (
                        seq_id INTEGER PRIMARY KEY,
                        rack_id TEXT NOT NULL,
                        decision_ts TEXT NOT NULL,
                        contract_version INTEGER NOT NULL,
                        config_hash TEXT NOT NULL,
                        fallback_tier TEXT NOT NULL,
                        dose_mg_l REAL NOT NULL,
                        frame_digest TEXT NOT NULL,
                        prev_hash TEXT NOT NULL,
                        entry_hash TEXT NOT NULL,
                        payload_json TEXT NOT NULL
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, OSError) as exc:
            self.backend_mode = "memory_fallback"
            self.fallback_reason = f"{type(exc).__name__}: {exc}"

    def _open_sqlite(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), isolation_level=None, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def seed_contract_if_absent(self, row: ContractRow) -> ContractRow:
        """Idempotently initialize a contract head and revision if absent."""
        if self.backend_mode != "sqlite_wal":
            if row.contract_id not in self._mem_active:
                self._mem_contracts.setdefault(row.contract_id, {})[row.version] = row
                self._mem_active[row.contract_id] = row.version
            return self.get_active_contract(row.contract_id)

        conn = self._open_sqlite()
        try:
            conn.execute("BEGIN IMMEDIATE")
            head = conn.execute(
                "SELECT active_version FROM contract_heads WHERE contract_id = ?",
                (row.contract_id,),
            ).fetchone()
            if head is None:
                conn.execute(
                    "INSERT INTO contract_heads (contract_id, active_version, updated_at_utc) VALUES (?, ?, ?)",
                    (row.contract_id, row.version, row.updated_at_utc),
                )
                conn.execute(
                    """
                    INSERT INTO contract_revisions (
                        contract_id, version, schema_rev, config_hash,
                        effective_from_utc, status, payload_json, updated_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row.contract_id,
                        row.version,
                        row.schema_rev,
                        row.config_hash,
                        row.effective_from_utc,
                        row.status,
                        row.payload_json,
                        row.updated_at_utc,
                    ),
                )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return self.get_active_contract(row.contract_id)

    def get_active_contract(self, contract_id: str) -> ContractRow:
        """Fetch currently active contract snapshot."""
        if self.backend_mode != "sqlite_wal":
            ver = self._mem_active.get(contract_id)
            if ver is None:
                raise ContractNotFoundError(contract_id)
            return self._mem_contracts[contract_id][ver]

        conn = self._open_sqlite()
        try:
            rec = conn.execute(
                """
                SELECT r.* FROM contract_revisions r
                JOIN contract_heads h
                  ON h.contract_id = r.contract_id AND h.active_version = r.version
                WHERE h.contract_id = ?
                """,
                (contract_id,),
            ).fetchone()
            if rec is None:
                raise ContractNotFoundError(contract_id)
            return self._row_to_contract(rec)
        finally:
            conn.close()

    def get_contract_revision(self, contract_id: str, version: int) -> ContractRow:
        """Fetch a specific historical or active contract revision."""
        if self.backend_mode != "sqlite_wal":
            revs = self._mem_contracts.get(contract_id, {})
            if version not in revs:
                raise ContractNotFoundError(f"{contract_id}@{version}")
            return revs[version]

        conn = self._open_sqlite()
        try:
            rec = conn.execute(
                "SELECT * FROM contract_revisions WHERE contract_id = ? AND version = ?",
                (contract_id, version),
            ).fetchone()
            if rec is None:
                raise ContractNotFoundError(f"{contract_id}@{version}")
            return self._row_to_contract(rec)
        finally:
            conn.close()

    def compare_and_swap_contract(
        self,
        contract_id: str,
        expected_version: int,
        new_row: ContractRow,
    ) -> ContractRow:
        """Atomically advance contract version using BEGIN IMMEDIATE optimistic check."""
        if self.backend_mode != "sqlite_wal":
            actual = self._mem_active.get(contract_id)
            if actual is None:
                raise ContractNotFoundError(contract_id)
            if actual != expected_version:
                raise StaleContractVersionError(contract_id, expected_version, actual)
            self._mem_contracts.setdefault(contract_id, {})[new_row.version] = new_row
            self._mem_active[contract_id] = new_row.version
            return new_row

        conn = self._open_sqlite()
        try:
            conn.execute("BEGIN IMMEDIATE")
            head = conn.execute(
                "SELECT active_version FROM contract_heads WHERE contract_id = ?",
                (contract_id,),
            ).fetchone()
            if head is None:
                raise ContractNotFoundError(contract_id)
            actual_version = int(head["active_version"])
            if actual_version != expected_version:
                raise StaleContractVersionError(contract_id, expected_version, actual_version)

            cur = conn.execute(
                "UPDATE contract_heads SET active_version = ?, updated_at_utc = ? WHERE contract_id = ? AND active_version = ?",
                (new_row.version, new_row.updated_at_utc, contract_id, expected_version),
            )
            if cur.rowcount != 1:
                raise StaleContractVersionError(contract_id, expected_version, actual_version)

            conn.execute(
                """
                INSERT OR REPLACE INTO contract_revisions (
                    contract_id, version, schema_rev, config_hash,
                    effective_from_utc, status, payload_json, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_row.contract_id,
                    new_row.version,
                    new_row.schema_rev,
                    new_row.config_hash,
                    new_row.effective_from_utc,
                    new_row.status,
                    new_row.payload_json,
                    new_row.updated_at_utc,
                ),
            )
            conn.execute("COMMIT")
            return new_row
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def list_contract_revisions(self, contract_id: str) -> list[ContractRow]:
        """List all stored revisions ordered by ascending version."""
        if self.backend_mode != "sqlite_wal":
            revs = self._mem_contracts.get(contract_id, {})
            return [revs[v] for v in sorted(revs)]

        conn = self._open_sqlite()
        try:
            rows = conn.execute(
                "SELECT * FROM contract_revisions WHERE contract_id = ? ORDER BY version ASC",
                (contract_id,),
            ).fetchall()
            return [self._row_to_contract(r) for r in rows]
        finally:
            conn.close()

    def append_audit_row(self, row: AuditLedgerRow) -> None:
        """Persist an audit chain entry."""
        if self.backend_mode != "sqlite_wal":
            self._mem_audit.append(row)
            return

        conn = self._open_sqlite()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO feature_audit_ledger (
                    seq_id, rack_id, decision_ts, contract_version,
                    config_hash, fallback_tier, dose_mg_l, frame_digest,
                    prev_hash, entry_hash, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row.seq_id,
                    row.rack_id,
                    row.decision_ts,
                    row.contract_version,
                    row.config_hash,
                    row.fallback_tier,
                    row.dose_mg_l,
                    row.frame_digest,
                    row.prev_hash,
                    row.entry_hash,
                    row.payload_json,
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def list_audit_rows(self) -> list[AuditLedgerRow]:
        """Return all audit rows ordered by sequence ID."""
        if self.backend_mode != "sqlite_wal":
            return list(self._mem_audit)

        conn = self._open_sqlite()
        try:
            rows = conn.execute("SELECT * FROM feature_audit_ledger ORDER BY seq_id ASC").fetchall()
            return [
                AuditLedgerRow(
                    seq_id=int(r["seq_id"]),
                    rack_id=str(r["rack_id"]),
                    decision_ts=str(r["decision_ts"]),
                    contract_version=int(r["contract_version"]),
                    config_hash=str(r["config_hash"]),
                    fallback_tier=str(r["fallback_tier"]),
                    dose_mg_l=float(r["dose_mg_l"]),
                    frame_digest=str(r["frame_digest"]),
                    prev_hash=str(r["prev_hash"]),
                    entry_hash=str(r["entry_hash"]),
                    payload_json=str(r["payload_json"]),
                )
                for r in rows
            ]
        finally:
            conn.close()

    @staticmethod
    def write_atomic_json(target_path: str | Path, payload: dict[str, Any]) -> Path:
        """Atomically write JSON with fsync + os.replace to avoid torn exports."""
        dest = Path(target_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        fd, tmp_name = tempfile.mkstemp(prefix=".desal_tmp_", suffix=".json", dir=str(dest.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, dest)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise
        return dest

    @staticmethod
    def _row_to_contract(rec: sqlite3.Row) -> ContractRow:
        return ContractRow(
            contract_id=str(rec["contract_id"]),
            version=int(rec["version"]),
            schema_rev=str(rec["schema_rev"]),
            config_hash=str(rec["config_hash"]),
            effective_from_utc=str(rec["effective_from_utc"]),
            status=str(rec["status"]),
            payload_json=str(rec["payload_json"]),
            updated_at_utc=str(rec["updated_at_utc"]),
        )
