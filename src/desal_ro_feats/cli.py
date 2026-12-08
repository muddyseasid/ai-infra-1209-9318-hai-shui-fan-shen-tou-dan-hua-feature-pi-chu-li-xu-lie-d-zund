"""Command-line interface for SWRO dosing feature bridging and outage fallback."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence

from desal_ro_feats.desal_db import StaleContractVersionError
from desal_ro_feats.membrane_schema_bridge import FeatureDagSpec, FeatureGraphCycleError, MembraneSchemaBridgeService
from desal_ro_feats.pipeline import DesalFeaturePipeline, load_json_file


def _default_sample_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "sample_data"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="desal-ro-feats",
        description="Seawater RO desalination feature bridge and turbidity outage fallback CLI",
    )
    parser.add_argument("--db-path", default=None, help="SQLite vault path (default: DESAL_VAULT_DB or /tmp/desal_ro_vault.sqlite)")
    parser.add_argument("--policy-path", default=None, help="Policy JSON path")
    parser.add_argument("--seed-path", default=None, help="Seed contract JSON path")

    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run nominal SWRO dosing stream assembly")
    p_demo.add_argument("--input", default=None, help="Override stream JSON file")
    p_demo.add_argument("--export-audit", default=None, help="Optional path for atomic audit JSON export")

    p_deg = sub.add_parser("degraded", help="Run degraded turbidity outage and future TMP leak stream")
    p_deg.add_argument("--input", default=None, help="Override dirty stream JSON file")

    p_up = sub.add_parser("upgrade-contract", help="Upgrade active contract with optimistic version check")
    p_up.add_argument("--expected-version", type=int, required=True)
    p_up.add_argument("--schema-rev", default="v3_fouling_comp")
    p_up.add_argument("--compaction-factor", type=float, default=1.055)
    p_up.add_argument("--uf-proxy-gain", type=float, default=13.2)

    p_rb = sub.add_parser("rollback-contract", help="Rollback active contract to an earlier version")
    p_rb.add_argument("--expected-version", type=int, required=True)
    p_rb.add_argument("--target-version", type=int, required=True)

    p_probe = sub.add_parser("probe-leak", help="Run offline slice & PSI drift benchmark probe")
    p_probe.add_argument("--bench", default=None, help="Benchmark JSON file")

    sub.add_parser("verify-ledger", help="Verify SHA-256 hash chain integrity of persisted audit ledger")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    sample_dir = _default_sample_dir()

    pipeline = DesalFeaturePipeline(
        db_path=args.db_path,
        policy_path=args.policy_path,
        seed_path=args.seed_path,
    )

    if args.command == "demo":
        src = Path(args.input) if args.input else sample_dir / "ro_membrane_nominal_stream.json"
        payload = load_json_file(src)
        result = pipeline.assemble_dosing_frames(payload, record_audit=True)
        if args.export_audit:
            result["export"] = pipeline.audit_ledger.export_ledger_atomic(args.export_audit)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "degraded":
        src = Path(args.input) if args.input else sample_dir / "ro_turbidity_outage_dirty.json"
        payload = load_json_file(src)
        result = pipeline.assemble_dosing_frames(payload, record_audit=True)
        dag_check: dict[str, object] = {"cycle_detected": False}
        if "cyclic_dag_candidate" in payload:
            try:
                MembraneSchemaBridgeService.validate_and_toposort(
                    FeatureDagSpec.from_mapping(payload["cyclic_dag_candidate"])
                )
            except FeatureGraphCycleError as exc:
                dag_check = {"cycle_detected": True, "cycle_path": exc.cycle_path, "error": str(exc)}
        result["cyclic_dag_probe"] = dag_check
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if args.command == "upgrade-contract":
        params = pipeline.active_contract.parameters.to_dict()
        params["compaction_factor"] = args.compaction_factor
        params["uf_proxy_gain"] = args.uf_proxy_gain
        try:
            out = pipeline.upgrade_contract(
                expected_version=args.expected_version,
                new_schema_rev=args.schema_rev,
                effective_from_utc="2026-12-07T08:00:00Z",
                parameters=params,
            )
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
        except StaleContractVersionError as exc:
            print(json.dumps({"error": str(exc), "code": "ERR_STALE_CONTRACT_VERSION"}), file=sys.stderr)
            return 2

    if args.command == "rollback-contract":
        try:
            out = pipeline.rollback_contract(
                expected_version=args.expected_version,
                target_version=args.target_version,
            )
            print(json.dumps(out, indent=2, ensure_ascii=False))
            return 0
        except StaleContractVersionError as exc:
            print(json.dumps({"error": str(exc), "code": "ERR_STALE_CONTRACT_VERSION"}), file=sys.stderr)
            return 2

    if args.command == "probe-leak":
        src = Path(args.bench) if args.bench else sample_dir / "ro_eval_bench.json"
        bench = load_json_file(src)
        report = pipeline.evaluate_benchmark(bench)
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
        return 0

    if args.command == "verify-ledger":
        status = pipeline.verify_audit_chain()
        print(json.dumps(status.to_dict(), indent=2, ensure_ascii=False))
        return 0 if status.valid else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
