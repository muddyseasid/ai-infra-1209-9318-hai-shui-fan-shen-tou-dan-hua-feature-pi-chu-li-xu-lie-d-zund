"""Standard-library ThreadingHTTPServer exposing SWRO feature bridge & audit routes."""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any, Sequence

from desal_ro_feats.desal_db import ContractNotFoundError, StaleContractVersionError
from desal_ro_feats.membrane_schema_bridge import FeatureGraphCycleError, UnknownSchemaVersionError
from desal_ro_feats.pipeline import DesalFeaturePipeline


ROUTE_MANIFEST: list[dict[str, str]] = [
    {"method": "GET", "path": "/healthz", "description": "Service and storage readiness probe"},
    {"method": "GET", "path": "/routes", "description": "List all supported HTTP JSON routes"},
    {"method": "GET", "path": "/api/contracts", "description": "Inspect active contract and revision history"},
    {"method": "POST", "path": "/api/pipeline/assemble", "description": "Assemble causal SWRO dosing feature frames"},
    {"method": "POST", "path": "/api/contracts/upgrade", "description": "Optimistic-lock contract upgrade with invalidation"},
    {"method": "POST", "path": "/api/contracts/rollback", "description": "Rollback active contract revision"},
    {"method": "POST", "path": "/api/audit/verify", "description": "Verify SHA-256 hash-chained feature audit ledger"},
    {"method": "POST", "path": "/api/probe/evaluate", "description": "Run offline slice and PSI drift evaluation"},
]


def make_handler(pipeline: DesalFeaturePipeline, lock: threading.Lock) -> type[BaseHTTPRequestHandler]:
    """Create a thread-safe BaseHTTPRequestHandler bound to a pipeline instance."""

    class DesalRequestHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            raw_len = self.headers.get("Content-Length", "0")
            try:
                content_len = int(raw_len)
            except ValueError as exc:
                raise ValueError("invalid Content-Length header") from exc
            if content_len < 0 or content_len > 2_000_000:
                raise ValueError("Content-Length out of range")
            raw_bytes = self.rfile.read(content_len) if content_len > 0 else b"{}"
            try:
                parsed = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"malformed JSON payload: {exc}") from exc
            if not isinstance(parsed, dict):
                raise ValueError("JSON request body must be an object")
            return parsed

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/healthz":
                with lock:
                    contract = pipeline.active_contract
                    mode = pipeline.storage.backend_mode
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "service": "desal_ro_feats",
                        "backend_mode": mode,
                        "contract_version": contract.version,
                        "config_hash": contract.config_hash,
                    },
                )
                return

            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": ROUTE_MANIFEST})
                return

            if path == "/api/contracts":
                with lock:
                    active = pipeline.contract_vault.get_active_contract(pipeline.active_contract.contract_id)
                    revs = pipeline.contract_vault.list_revisions(pipeline.active_contract.contract_id)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "active": active.to_dict(),
                        "revisions": [r.to_dict() for r in revs],
                    },
                )
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown route: {path}"})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            try:
                body = self._read_json_body()
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "ERR_BAD_REQUEST"})
                return

            with lock:
                try:
                    if path == "/api/pipeline/assemble":
                        record_audit = bool(body.get("record_audit", True))
                        res = pipeline.assemble_dosing_frames(body, record_audit=record_audit)
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/api/contracts/upgrade":
                        expected_version = int(body["expected_version"])
                        new_schema_rev = str(body["new_schema_rev"])
                        effective_from = str(body.get("effective_from_utc", "2026-12-07T08:00:00Z"))
                        params = dict(body["parameters"])
                        res = pipeline.upgrade_contract(
                            expected_version=expected_version,
                            new_schema_rev=new_schema_rev,
                            effective_from_utc=effective_from,
                            parameters=params,
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/api/contracts/rollback":
                        expected_version = int(body["expected_version"])
                        target_version = int(body["target_version"])
                        res = pipeline.rollback_contract(
                            expected_version=expected_version,
                            target_version=target_version,
                        )
                        self._send_json(HTTPStatus.OK, res)
                        return

                    if path == "/api/audit/verify":
                        res = pipeline.verify_audit_chain()
                        summary = pipeline.audit_ledger.summarize_epoch()
                        self._send_json(
                            HTTPStatus.OK,
                            {"verification": res.to_dict(), "epoch_summary": summary.to_dict()},
                        )
                        return

                    if path == "/api/probe/evaluate":
                        report = pipeline.evaluate_benchmark(body)
                        self._send_json(HTTPStatus.OK, report.to_dict())
                        return

                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"unknown route: {path}"})
                except StaleContractVersionError as exc:
                    self._send_json(
                        HTTPStatus.CONFLICT,
                        {
                            "error": str(exc),
                            "code": "ERR_STALE_CONTRACT_VERSION",
                            "expected_version": exc.expected_version,
                            "actual_version": exc.actual_version,
                        },
                    )
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    FeatureGraphCycleError,
                    UnknownSchemaVersionError,
                    ContractNotFoundError,
                ) as exc:
                    self._send_json(
                        HTTPStatus.BAD_REQUEST,
                        {"error": str(exc), "code": "ERR_INVALID_PARAMETERS"},
                    )

    return DesalRequestHandler


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    pipeline: DesalFeaturePipeline | None = None,
) -> ThreadingHTTPServer:
    """Instantiate ThreadingHTTPServer bound to a DesalFeaturePipeline."""
    active_pipeline = pipeline or DesalFeaturePipeline()
    lock = threading.Lock()
    handler_cls = make_handler(active_pipeline, lock)
    return ThreadingHTTPServer((host, port), handler_cls)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SWRO desal_ro_feats HTTP server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db-path", default=None)
    args = parser.parse_args(argv)

    pipeline = DesalFeaturePipeline(db_path=args.db_path)
    srv = create_server(host=args.host, port=args.port, pipeline=pipeline)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
