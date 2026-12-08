"""End-to-end integration tests for CLI, live ThreadingHTTPServer, and DB fallback."""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

from desal_ro_feats.cli import main as cli_main
from desal_ro_feats.pipeline import DesalFeaturePipeline, load_json_file
from desal_ro_feats.server import create_server


def _sample_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "sample_data"


class TestEndToEndDesalPipeline(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "e2e_vault.sqlite"

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_cli_demo_and_atomic_audit_export(self) -> None:
        export_path = Path(self._tmpdir.name) / "audit_out.json"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(["--db-path", str(self.db_path), "demo", "--export-audit", str(export_path)])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["backend_mode"], "sqlite_wal")
        self.assertEqual(len(payload["dosing_recommendations"]), 3)
        self.assertTrue(payload["audit_chain"]["valid"])
        self.assertTrue(export_path.is_file())

    def test_cli_degraded_blocks_future_leak_and_engages_fallbacks(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(["--db-path", str(self.db_path), "degraded"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())

        rack_a1 = next(r for r in payload["racks"] if r["rack_id"] == "RO-TRAIN-A1")
        self.assertEqual(rack_a1["stream_guard"]["reason_counts"].get("FUTURE_TMP_LEAK"), 1)
        self.assertEqual(rack_a1["stream_guard"]["reason_counts"].get("SAME_TICK_LEAK"), 1)
        self.assertEqual(rack_a1["turbidity_latest"]["tier"], "TIER3_TIDAL_BASELINE")
        self.assertIn("sdi15", rack_a1["welford_stats"]["frozen_channels"])

        rack_b2 = next(r for r in payload["racks"] if r["rack_id"] == "RO-TRAIN-B2")
        self.assertEqual(rack_b2["turbidity_latest"]["tier"], "TIER2_UF_PERMEATE_PROXY")

        rack_c3 = next(r for r in payload["racks"] if r["rack_id"] == "RO-TRAIN-C3")
        self.assertTrue(rack_c3["turbidity_latest"]["ood_rejected"])
        self.assertTrue(payload["cyclic_dag_probe"]["cycle_detected"])

    def test_cli_probe_leak_benchmark(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(["--db-path", str(self.db_path), "probe-leak"])
        self.assertEqual(rc, 0)
        report = json.loads(buf.getvalue())
        self.assertFalse(report["psi_alert"])
        slice_names = {s["slice_name"]: s["status"] for s in report["slices"]}
        self.assertEqual(slice_names["maintenance_bypass_empty"], "EMPTY_SLICE")
        self.assertEqual(slice_names["neap_ebb_dry_all_negative"], "ALL_NEGATIVE_NO_POSITIVES")

    def test_contract_upgrade_propagates_config_hash_invalidation(self) -> None:
        pipeline = DesalFeaturePipeline(db_path=self.db_path)
        nominal = load_json_file(_sample_dir() / "ro_membrane_nominal_stream.json")
        res1 = pipeline.assemble_dosing_frames(nominal)
        old_hash = res1["contract"]["config_hash"]

        params = dict(res1["contract"]["parameters"])
        params["compaction_factor"] = 1.095
        params["uf_proxy_gain"] = 14.0
        up = pipeline.upgrade_contract(
            expected_version=res1["contract"]["version"],
            new_schema_rev="v3_fouling_comp",
            effective_from_utc="2026-12-07T09:00:00Z",
            parameters=params,
        )
        new_hash = up["contract"]["config_hash"]
        self.assertNotEqual(old_hash, new_hash)
        self.assertEqual(
            up["invalidation_event"]["notified_subscribers"],
            ["membrane_schema_bridge", "turbidity_outage_fallback", "permeate_feat_audit"],
        )

        res2 = pipeline.assemble_dosing_frames(nominal)
        self.assertEqual(res2["invalidation_counts"]["schema_bridge"], 1)
        self.assertEqual(res2["invalidation_counts"]["turbidity_fallback"], 1)
        self.assertEqual(res2["invalidation_counts"]["audit_ledger"], 1)
        self.assertEqual(res2["contract"]["config_hash"], new_hash)

    def test_http_server_routes_assemble_and_malformed_json_400(self) -> None:
        pipeline = DesalFeaturePipeline(db_path=self.db_path)
        srv = create_server(host="127.0.0.1", port=0, pipeline=pipeline)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(health["status"], "ok")

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes", timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                routes = json.loads(resp.read().decode("utf-8"))
                paths = {r["path"] for r in routes["routes"]}
                self.assertIn("/api/pipeline/assemble", paths)

            nominal_bytes = (_sample_dir() / "ro_membrane_nominal_stream.json").read_bytes()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/pipeline/assemble",
                data=nominal_bytes,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=3) as resp:
                self.assertEqual(resp.status, 200)
                assembled = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(assembled["audit_chain"]["valid"])

            bad_req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/pipeline/assemble",
                data=b"{not-valid-json",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(bad_req, timeout=3)
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_unwritable_db_path_falls_back_gracefully(self) -> None:
        blocker_file = Path(self._tmpdir.name) / "regular_file_blocker"
        blocker_file.write_text("occupied", encoding="utf-8")
        unwritable_db = blocker_file / "nested.sqlite"

        pipeline = DesalFeaturePipeline(db_path=unwritable_db)
        self.assertEqual(pipeline.storage.backend_mode, "memory_fallback")
        self.assertIsNotNone(pipeline.storage.fallback_reason)

        nominal = load_json_file(_sample_dir() / "ro_membrane_nominal_stream.json")
        res = pipeline.assemble_dosing_frames(nominal)
        self.assertEqual(res["backend_mode"], "memory_fallback")
        self.assertEqual(len(res["dosing_recommendations"]), 3)
        self.assertTrue(res["audit_chain"]["valid"])


if __name__ == "__main__":
    unittest.main()
