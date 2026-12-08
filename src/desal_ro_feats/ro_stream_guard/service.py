"""Point-in-time stream guard preventing future TMP and fouling leakage."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Iterable

from .contracts import (
    CausalStreamResult,
    REASON_DUPLICATE_EVENT,
    REASON_FUTURE_TMP_LEAK,
    REASON_INVALID_TIMESTAMP,
    REASON_NONFINITE_READING,
    REASON_SAME_TICK_LEAK,
    REASON_STALE_WINDOW,
    RejectedTelemetryRecord,
    RoTelemetryEvent,
    StreamGuardPolicy,
)


def parse_utc_epoch_ms(ts_text: str, require_timezone: bool = True) -> int:
    """Normalize ISO-8601 timestamps (Z or explicit offset) to integer UTC epoch ms."""
    cleaned = ts_text.strip()
    if not cleaned:
        raise ValueError("empty timestamp")
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        if require_timezone:
            raise ValueError(f"timezone offset required in timestamp: {ts_text}")
        dt = dt.replace(tzinfo=timezone.utc)
    dt_utc = dt.astimezone(timezone.utc)
    return int(round(dt_utc.timestamp() * 1000.0))


class RoStreamGuardService:
    """Filters SWRO telemetry strictly to [decision_ts - max_staleness, decision_ts)."""

    def __init__(self, policy: StreamGuardPolicy | None = None) -> None:
        self.policy = policy or StreamGuardPolicy()
        self.policy.validate()

    def filter_point_in_time(
        self,
        rack_id: str,
        decision_ts: str,
        events: Iterable[RoTelemetryEvent],
    ) -> CausalStreamResult:
        """Admit only strictly causal telemetry events prior to decision_ts."""
        decision_ms = parse_utc_epoch_ms(decision_ts, require_timezone=self.policy.require_timezone)
        max_stale_ms = self.policy.max_staleness_sec * 1000

        admitted_pairs: list[tuple[int, int, RoTelemetryEvent]] = []
        rejected: list[RejectedTelemetryRecord] = []
        reason_counts: dict[str, int] = {}
        seen_ids: set[str] = set()

        last_raw_ms: int | None = None
        out_of_order = 0

        for idx, ev in enumerate(events):
            if ev.rack_id != rack_id:
                continue
            if not self._is_finite_sample(ev):
                self._record_reject(
                    rejected,
                    reason_counts,
                    ev.event_id,
                    rack_id,
                    ev.event_ts,
                    decision_ts,
                    REASON_NONFINITE_READING,
                    "telemetry contains NaN/Inf or negative physical measurement",
                )
                continue

            try:
                event_ms = parse_utc_epoch_ms(ev.event_ts, require_timezone=self.policy.require_timezone)
            except ValueError as exc:
                self._record_reject(
                    rejected,
                    reason_counts,
                    ev.event_id,
                    rack_id,
                    ev.event_ts,
                    decision_ts,
                    REASON_INVALID_TIMESTAMP,
                    str(exc),
                )
                continue

            if event_ms > decision_ms:
                self._record_reject(
                    rejected,
                    reason_counts,
                    ev.event_id,
                    rack_id,
                    ev.event_ts,
                    decision_ts,
                    REASON_FUTURE_TMP_LEAK,
                    f"event_ms={event_ms} strictly exceeds decision_ms={decision_ms}",
                )
                continue

            if event_ms == decision_ms and not self.policy.allow_same_tick:
                self._record_reject(
                    rejected,
                    reason_counts,
                    ev.event_id,
                    rack_id,
                    ev.event_ts,
                    decision_ts,
                    REASON_SAME_TICK_LEAK,
                    "half-open interval [t0, decision_ts) excludes boundary equality",
                )
                continue

            if decision_ms - event_ms > max_stale_ms:
                self._record_reject(
                    rejected,
                    reason_counts,
                    ev.event_id,
                    rack_id,
                    ev.event_ts,
                    decision_ts,
                    REASON_STALE_WINDOW,
                    f"age_ms={decision_ms - event_ms} exceeds max_stale_ms={max_stale_ms}",
                )
                continue

            if ev.event_id in seen_ids:
                self._record_reject(
                    rejected,
                    reason_counts,
                    ev.event_id,
                    rack_id,
                    ev.event_ts,
                    decision_ts,
                    REASON_DUPLICATE_EVENT,
                    "duplicate event_id suppressed",
                )
                continue
            seen_ids.add(ev.event_id)

            if last_raw_ms is not None and event_ms < last_raw_ms:
                out_of_order += 1
            last_raw_ms = event_ms
            admitted_pairs.append((event_ms, idx, ev))

        admitted_pairs.sort(key=lambda item: (item[0], item[1]))
        ordered_events = tuple(item[2] for item in admitted_pairs)
        ordered_times = [item[0] for item in admitted_pairs]

        slope_hr = self._causal_ols_tmp_slope_per_hr(ordered_times, ordered_events)
        latest_age_sec: float | None = None
        if ordered_times:
            latest_age_sec = (decision_ms - ordered_times[-1]) / 1000.0

        return CausalStreamResult(
            rack_id=rack_id,
            decision_ts=decision_ts,
            decision_ts_ms=decision_ms,
            admitted_events=ordered_events,
            rejected_records=tuple(rejected),
            out_of_order_count=out_of_order,
            causal_tmp_slope_per_hr=slope_hr,
            latest_event_age_sec=latest_age_sec,
            reason_counts=reason_counts,
        )

    def _is_finite_sample(self, ev: RoTelemetryEvent) -> bool:
        core_vals = (ev.tmp_val, ev.recovery_val, ev.ec_val, ev.sdi15, ev.temp_c, ev.permeate_flux_lmh)
        if not all(math.isfinite(v) for v in core_vals):
            return False
        if ev.tmp_val < self.policy.min_tmp_value or ev.tmp_val > self.policy.max_tmp_value:
            return False
        if ev.ec_val < 0.0 or ev.sdi15 < 0.0 or ev.permeate_flux_lmh < 0.0:
            return False
        if ev.intake_ntu is not None and not math.isfinite(ev.intake_ntu):
            return False
        if ev.uf_permeate_ntu is not None and not math.isfinite(ev.uf_permeate_ntu):
            return False
        return True

    @staticmethod
    def _record_reject(
        rejected: list[RejectedTelemetryRecord],
        reason_counts: dict[str, int],
        event_id: str,
        rack_id: str,
        event_ts: str,
        decision_ts: str,
        code: str,
        detail: str,
    ) -> None:
        reason_counts[code] = reason_counts.get(code, 0) + 1
        rejected.append(
            RejectedTelemetryRecord(
                event_id=event_id,
                rack_id=rack_id,
                event_ts=event_ts,
                decision_ts=decision_ts,
                reason_code=code,
                detail=detail,
            )
        )

    @staticmethod
    def _causal_ols_tmp_slope_per_hr(
        times_ms: list[int],
        events: tuple[RoTelemetryEvent, ...],
    ) -> float:
        """Compute ordinary least-squares TMP trend slope (unit/hr) on admitted events only."""
        if len(events) < 2:
            return 0.0
        t0 = times_ms[0]
        xs = [(t - t0) / 3_600_000.0 for t in times_ms]
        ys = [ev.tmp_val for ev in events]
        n = float(len(xs))
        mean_x = sum(xs) / n
        mean_y = sum(ys) / n
        denom = sum((x - mean_x) ** 2 for x in xs)
        if denom <= 1e-12:
            return 0.0
        numer = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
        return numer / denom
