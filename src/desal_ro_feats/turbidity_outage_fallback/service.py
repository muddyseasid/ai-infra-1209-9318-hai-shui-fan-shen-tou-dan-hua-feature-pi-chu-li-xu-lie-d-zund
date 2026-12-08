"""3-tier turbidity outage fallback chain with temperature calibration and OOD energy gate."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Sequence

from .contracts import (
    TIER1_ONLINE_NEPHELO,
    TIER2_UF_PERMEATE_PROXY,
    TIER3_TIDAL_BASELINE,
    TurbidityOutagePolicy,
    TurbidityProbeInput,
    TurbidityResolution,
)


def shifted_logsumexp(logits: Sequence[float]) -> float:
    """Overflow/underflow-safe LogSumExp shifted by max logit."""
    if not logits:
        raise ValueError("logits must not be empty")
    m = max(logits)
    if not math.isfinite(m):
        raise ValueError("logits must be finite")
    acc = sum(math.exp(x - m) for x in logits)
    return m + math.log(acc)


def _sigmoid_temperature_scaled(logit: float, temperature: float) -> float:
    scaled = logit / temperature
    if scaled >= 0.0:
        z = math.exp(-scaled)
        return 1.0 / (1.0 + z)
    z = math.exp(scaled)
    return z / (1.0 + z)


def _parse_utc_seconds(ts_text: str) -> float:
    cleaned = ts_text.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).timestamp()


class TurbidityOutageFallbackService:
    """Resolves SWRO feed turbidity across 3 outage tiers and screens OOD excursions."""

    def __init__(self, policy: TurbidityOutagePolicy | None = None) -> None:
        self.policy = policy or TurbidityOutagePolicy()
        self.policy.validate()
        self._cache: dict[tuple[str, str, str], TurbidityResolution] = {}
        self.invalidation_count = 0

    def update_policy(self, new_policy: TurbidityOutagePolicy) -> bool:
        """Rotate turbidity fallback policy and invalidate cached resolutions on config_hash change."""
        new_policy.validate()
        changed = new_policy.config_hash != self.policy.config_hash
        self.policy = new_policy
        if changed:
            self._cache.clear()
            self.invalidation_count += 1
        return changed

    def resolve(self, probe: TurbidityProbeInput) -> TurbidityResolution:
        """Resolve effective NTU via 3-tier fallback and evaluate calibrated OOD energy."""
        cache_key = (probe.rack_id, probe.event_id, self.policy.config_hash)
        if cache_key in self._cache:
            return self._cache[cache_key]

        effective_ntu, tier, reason = self._select_tier(probe)
        logits = self._compute_fouling_logits(
            effective_ntu=effective_ntu,
            sdi15=probe.sdi15,
            tmp_kpa=probe.tmp_kpa_est,
            tier=tier,
        )
        # Raw uncalibrated softmax confidence for high-fouling class (class 2)
        lse_raw = shifted_logsumexp(logits)
        raw_probs = [math.exp(x - lse_raw) for x in logits]
        raw_conf = raw_probs[2]

        # Temperature-scaled calibrated risk probability
        temp = self.policy.calibration_temperature
        scaled_logits = [x / temp for x in logits]
        lse_scaled = shifted_logsumexp(scaled_logits)
        cal_probs = [math.exp(x - lse_scaled) for x in scaled_logits]
        cal_prob = cal_probs[2]

        # Helmholtz free energy OOD score: E(x) = -T * logsumexp(logits / T)
        # Higher (less negative) energy signals low total logit support / OOD shift
        energy = -temp * lse_scaled
        ood_rejected, ood_reason = self._check_ood(
            energy=energy,
            effective_ntu=effective_ntu,
            sdi15=probe.sdi15,
            tmp_kpa=probe.tmp_kpa_est,
        )
        if ood_rejected:
            # Clamp confidence under OOD excursion so downstream dosing refuses blind extrapolation
            cal_prob = min(cal_prob, _sigmoid_temperature_scaled(0.0, temp))

        res = TurbidityResolution(
            event_id=probe.event_id,
            rack_id=probe.rack_id,
            config_hash=self.policy.config_hash,
            effective_ntu=effective_ntu,
            tier=tier,
            fallback_reason=reason,
            raw_fouling_confidence=raw_conf,
            calibrated_fouling_prob=cal_prob,
            helmholtz_energy=energy,
            ood_rejected=ood_rejected,
            ood_reason=ood_reason,
        )
        self._cache[cache_key] = res
        return res

    def _select_tier(self, probe: TurbidityProbeInput) -> tuple[float, str, str]:
        intake_ok, intake_reason = self._is_intake_usable(probe)
        if intake_ok and probe.intake_ntu is not None:
            return float(probe.intake_ntu), TIER1_ONLINE_NEPHELO, "intake_nephelometer_nominal"

        uf_ok, uf_reason = self._is_uf_proxy_usable(probe)
        if uf_ok and probe.uf_permeate_ntu is not None:
            proxied = self.policy.uf_proxy_gain * float(probe.uf_permeate_ntu) + self.policy.uf_proxy_bias
            return proxied, TIER2_UF_PERMEATE_PROXY, f"{intake_reason}; switched_to_uf_proxy"

        key = f"{probe.tidal_phase}:{probe.season}"
        baseline = self.policy.tidal_season_baselines.get(key)
        if baseline is None:
            baseline = 12.0
            reason = f"{intake_reason}; {uf_reason}; default_plant_baseline"
        else:
            reason = f"{intake_reason}; {uf_reason}; tidal_season_baseline({key})"
        return float(baseline), TIER3_TIDAL_BASELINE, reason

    def _is_intake_usable(self, probe: TurbidityProbeInput) -> tuple[bool, str]:
        if probe.intake_status.upper() != "ONLINE":
            return False, f"intake_status={probe.intake_status}"
        if probe.intake_ntu is None or not math.isfinite(probe.intake_ntu):
            return False, "intake_ntu_missing"
        if probe.intake_ntu < self.policy.intake_min_ntu or probe.intake_ntu > self.policy.intake_max_ntu:
            return False, f"intake_ntu_out_of_range({probe.intake_ntu})"
        if probe.intake_ts is not None:
            try:
                dec_s = _parse_utc_seconds(probe.decision_ts)
                int_s = _parse_utc_seconds(probe.intake_ts)
                age = dec_s - int_s
                if age > self.policy.max_ntu_age_sec:
                    return False, f"intake_ntu_stale({int(age)}s)"
            except ValueError:
                return False, "intake_ts_invalid"
        return True, "ok"

    def _is_uf_proxy_usable(self, probe: TurbidityProbeInput) -> tuple[bool, str]:
        if probe.uf_status.upper() != "ONLINE":
            return False, f"uf_status={probe.uf_status}"
        if probe.uf_permeate_ntu is None or not math.isfinite(probe.uf_permeate_ntu):
            return False, "uf_permeate_ntu_missing"
        if probe.uf_permeate_ntu < 0.0 or probe.uf_permeate_ntu > self.policy.uf_max_ntu:
            return False, f"uf_permeate_out_of_range({probe.uf_permeate_ntu})"
        return True, "ok"

    @staticmethod
    def _compute_fouling_logits(
        effective_ntu: float,
        sdi15: float,
        tmp_kpa: float,
        tier: str,
    ) -> list[float]:
        # 3 regimes: [low_fouling, moderate_fouling, severe_fouling]
        # In-distribution samples yield stronger positive support; extreme OOD excursions yield flattened/negative logits
        dist_ntu = abs(effective_ntu - 16.0) / 35.0
        dist_sdi = abs(sdi15 - 3.0) / 2.2
        dist_tmp = abs(tmp_kpa - 1200.0) / 450.0
        envelope_penalty = max(0.0, dist_ntu + dist_sdi + dist_tmp - 2.4) * 2.2
        tier_penalty = 0.0 if tier == TIER1_ONLINE_NEPHELO else (0.35 if tier == TIER2_UF_PERMEATE_PROXY else 0.75)

        severity = 0.08 * effective_ntu + 0.55 * sdi15 + 0.0022 * tmp_kpa
        logit_low = 2.6 - 0.38 * severity - envelope_penalty - tier_penalty
        logit_mod = 1.4 + 0.12 * severity - envelope_penalty - tier_penalty
        logit_high = -1.2 + 0.42 * severity - envelope_penalty - tier_penalty
        return [logit_low, logit_mod, logit_high]

    def _check_ood(
        self,
        energy: float,
        effective_ntu: float,
        sdi15: float,
        tmp_kpa: float,
    ) -> tuple[bool, str | None]:
        reasons: list[str] = []
        if energy > self.policy.ood_energy_threshold:
            reasons.append(f"energy={energy:.3f}>{self.policy.ood_energy_threshold:.3f}")
        if effective_ntu > 90.0:
            reasons.append(f"ntu_excursion={effective_ntu:.2f}")
        if sdi15 > 5.5:
            reasons.append(f"sdi15_excursion={sdi15:.2f}")
        if tmp_kpa > 1750.0:
            reasons.append(f"tmp_excursion={tmp_kpa:.1f}")
        if reasons:
            return True, "TURB_OOD_EXCURSION: " + ", ".join(reasons)
        return False, None
