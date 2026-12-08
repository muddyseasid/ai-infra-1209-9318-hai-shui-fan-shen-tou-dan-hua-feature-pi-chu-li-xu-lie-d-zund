"""Unit tests for ro_stream_guard point-in-time causality and watermark checks."""

from __future__ import annotations

import math
import unittest

from desal_ro_feats.ro_stream_guard import (
    RoStreamGuardService,
    RoTelemetryEvent,
    StreamGuardPolicy,
    parse_utc_epoch_ms,
)


def _make_event(event_id: str, event_ts: str, tmp_val: float = 1150.0, rack_id: str = "RO-A1") -> RoTelemetryEvent:
    return RoTelemetryEvent(
        event_id=event_id,
        rack_id=rack_id,
        event_ts=event_ts,
        tmp_val=tmp_val,
        recovery_val=45.0,
        ec_val=51500.0,
        sdi15=3.0,
        temp_c=24.0,
        permeate_flux_lmh=14.5,
    )


class TestRoStreamGuard(unittest.TestCase):
    def setUp(self) -> None:
        self.guard = RoStreamGuardService(StreamGuardPolicy(max_staleness_sec=900))
        self.decision_ts = "2026-12-07T06:00:00Z"

    def test_future_tmp_leak_blocked_and_invariant(self) -> None:
        base_events = [
            _make_event("e1", "2026-12-07T05:50:00Z", tmp_val=1120.0),
            _make_event("e2", "2026-12-07T05:55:00Z", tmp_val=1135.0),
        ]
        with_future = base_events + [
            _make_event("e_future", "2026-12-07T06:05:00Z", tmp_val=1950.0),
        ]
        res_clean = self.guard.filter_point_in_time("RO-A1", self.decision_ts, base_events)
        res_future = self.guard.filter_point_in_time("RO-A1", self.decision_ts, with_future)

        self.assertEqual([e.event_id for e in res_clean.admitted_events], ["e1", "e2"])
        self.assertEqual(res_clean.admitted_events, res_future.admitted_events)
        self.assertAlmostEqual(res_clean.causal_tmp_slope_per_hr, res_future.causal_tmp_slope_per_hr, places=12)
        self.assertEqual(res_future.reason_counts.get("FUTURE_TMP_LEAK"), 1)

    def test_same_tick_boundary_excluded_half_open(self) -> None:
        events = [
            _make_event("e1", "2026-12-07T05:58:00Z", tmp_val=1140.0),
            _make_event("e_eq", "2026-12-07T06:00:00Z", tmp_val=1620.0),
        ]
        res = self.guard.filter_point_in_time("RO-A1", self.decision_ts, events)
        self.assertEqual([e.event_id for e in res.admitted_events], ["e1"])
        self.assertEqual(res.reason_counts.get("SAME_TICK_LEAK"), 1)

    def test_timezone_offsets_normalized_to_utc(self) -> None:
        ms_z = parse_utc_epoch_ms("2026-12-07T06:00:00Z")
        ms_plus8 = parse_utc_epoch_ms("2026-12-07T14:00:00+08:00")
        self.assertEqual(ms_z, ms_plus8)

        ev = _make_event("e_plus8", "2026-12-07T13:55:00+08:00", tmp_val=1150.0)
        res = self.guard.filter_point_in_time("RO-A1", self.decision_ts, [ev])
        self.assertEqual(len(res.admitted_events), 1)
        self.assertEqual(res.latest_event_age_sec, 300.0)

    def test_stale_telemetry_rejected(self) -> None:
        events = [
            _make_event("e_old", "2026-12-07T05:30:00Z", tmp_val=1100.0),
            _make_event("e_ok", "2026-12-07T05:50:00Z", tmp_val=1120.0),
        ]
        res = self.guard.filter_point_in_time("RO-A1", self.decision_ts, events)
        self.assertEqual([e.event_id for e in res.admitted_events], ["e_ok"])
        self.assertEqual(res.reason_counts.get("STALE_TELEMETRY_WINDOW"), 1)

    def test_duplicate_event_ids_and_out_of_order_sorted(self) -> None:
        events = [
            _make_event("e2", "2026-12-07T05:56:00Z", tmp_val=1160.0),
            _make_event("e1", "2026-12-07T05:52:00Z", tmp_val=1140.0),
            _make_event("e1", "2026-12-07T05:52:00Z", tmp_val=1140.0),
        ]
        res = self.guard.filter_point_in_time("RO-A1", self.decision_ts, events)
        self.assertEqual([e.event_id for e in res.admitted_events], ["e1", "e2"])
        self.assertEqual(res.out_of_order_count, 1)
        self.assertEqual(res.reason_counts.get("DUPLICATE_EVENT_ID"), 1)

    def test_nonfinite_and_naive_timestamps_rejected(self) -> None:
        events = [
            _make_event("e_nan", "2026-12-07T05:55:00Z", tmp_val=math.nan),
            _make_event("e_naive", "2026-12-07T05:55:00", tmp_val=1140.0),
        ]
        res = self.guard.filter_point_in_time("RO-A1", self.decision_ts, events)
        self.assertEqual(len(res.admitted_events), 0)
        self.assertEqual(res.reason_counts.get("NONFINITE_READING"), 1)
        self.assertEqual(res.reason_counts.get("INVALID_TIMESTAMP"), 1)


if __name__ == "__main__":
    unittest.main()
