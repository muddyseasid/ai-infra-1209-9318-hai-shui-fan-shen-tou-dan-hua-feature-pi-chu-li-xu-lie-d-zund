"""Batch-invariant masked feature packing and antiscalant dosing recommendation."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Sequence

from .contracts import (
    BatchPackConfig,
    FEATURE_NAMES,
    PackedDoseBatch,
    RackDoseScore,
    RackFeatureSequence,
)


class DoseBatchPackerService:
    """Packs mixed-length RO sequences and guarantees exact batch=1 vs batch=N parity."""

    def __init__(self, config: BatchPackConfig | None = None) -> None:
        self.config = config or BatchPackConfig()
        self.config.validate()

    def pack_batch(self, sequences: Sequence[RackFeatureSequence]) -> PackedDoseBatch:
        """Right-pad variable-length rack sequences with zeros and emit explicit 0/1 masks."""
        if not sequences:
            return PackedDoseBatch(
                rack_ids=(),
                tensor=(),
                valid_mask=(),
                lengths=(),
                max_len=0,
                feature_dim=len(FEATURE_NAMES),
            )
        fdim = len(FEATURE_NAMES)
        max_len = max((len(seq.steps) for seq in sequences), default=0)
        zero_vec = (0.0,) * fdim
        rows: list[tuple[tuple[float, ...], ...]] = []
        masks: list[tuple[int, ...]] = []
        lengths: list[int] = []
        rack_ids: list[str] = []

        for seq in sequences:
            n_steps = len(seq.steps)
            pad_len = max_len - n_steps
            row_vecs = [step.as_vector() for step in seq.steps] + [zero_vec] * pad_len
            row_mask = [1] * n_steps + [0] * pad_len
            rows.append(tuple(row_vecs))
            masks.append(tuple(row_mask))
            lengths.append(n_steps)
            rack_ids.append(seq.rack_id)

        return PackedDoseBatch(
            rack_ids=tuple(rack_ids),
            tensor=tuple(rows),
            valid_mask=tuple(masks),
            lengths=tuple(lengths),
            max_len=max_len,
            feature_dim=fdim,
        )

    def score_packed_batch(
        self,
        packed: PackedDoseBatch,
        ood_flags: Sequence[bool] | None = None,
    ) -> list[RackDoseScore]:
        """Compute masked per-sample normalized dosing scores strictly isolated per row."""
        n_rows = len(packed.rack_ids)
        flags = list(ood_flags) if ood_flags is not None else [False] * n_rows
        if len(flags) != n_rows:
            raise ValueError("ood_flags length must match batch size")

        results: list[RackDoseScore] = []
        for row_idx in range(n_rows):
            rack_id = packed.rack_ids[row_idx]
            row_tensor = packed.tensor[row_idx]
            row_mask = packed.valid_mask[row_idx]
            ood_flag = flags[row_idx]
            results.append(self._score_single_masked_row(rack_id, row_tensor, row_mask, ood_flag))
        return results

    def pack_and_score(self, sequences: Sequence[RackFeatureSequence]) -> list[RackDoseScore]:
        """Convenience entrypoint packing variable-length sequences and scoring each rack."""
        packed = self.pack_batch(sequences)
        ood_flags = [seq.ood_rejected for seq in sequences]
        return self.score_packed_batch(packed, ood_flags=ood_flags)

    def _score_single_masked_row(
        self,
        rack_id: str,
        row_tensor: tuple[tuple[float, ...], ...],
        row_mask: tuple[int, ...],
        ood_rejected: bool,
    ) -> RackDoseScore:
        valid_indices = [t for t, m in enumerate(row_mask) if m == 1]
        valid_count = len(valid_indices)
        if valid_count == 0:
            digest = self._digest_valid_steps(rack_id, [])
            return RackDoseScore(
                rack_id=rack_id,
                valid_steps=0,
                recommended_dose_mg_l=self.config.base_dose_mg_l,
                raw_score_logit=0.0,
                ema_fouling_index=0.0,
                tmp_z_latest=0.0,
                sdi_z_latest=0.0,
                ec_z_latest=0.0,
                ood_clamped=ood_rejected,
                frame_digest=digest,
            )

        # Extract strictly unmasked vectors along time dimension (never touch pad tokens)
        valid_vecs = [row_tensor[t] for t in valid_indices]
        tmp_z = self._masked_latest_zscore([v[0] for v in valid_vecs], self.config.welford_eps)
        sdi_z = self._masked_latest_zscore([v[1] for v in valid_vecs], self.config.welford_eps)
        ec_z = self._masked_latest_zscore([v[2] for v in valid_vecs], self.config.welford_eps)

        # Causal EMA of fouling_resistance_index (col 4) over valid timesteps only
        alpha = self.config.ema_alpha
        ema_fouling = valid_vecs[0][4]
        for vec in valid_vecs[1:]:
            ema_fouling = alpha * vec[4] + (1.0 - alpha) * ema_fouling

        latest = valid_vecs[-1]
        turb_norm = latest[3] / 20.0
        fouling_idx = latest[4]

        w = self.config.weights
        logit = (
            w.get("tmp_z", 0.0) * tmp_z
            + w.get("sdi_z", 0.0) * sdi_z
            + w.get("ec_z", 0.0) * ec_z
            + w.get("turb_norm", 0.0) * turb_norm
            + w.get("fouling_idx", 0.0) * fouling_idx
            + w.get("ema_fouling", 0.0) * ema_fouling
        )
        raw_dose = self.config.base_dose_mg_l + logit
        dose = max(self.config.min_dose_mg_l, min(self.config.max_dose_mg_l, raw_dose))
        if ood_rejected:
            dose = min(dose, self.config.ood_clamp_dose_mg_l)

        digest = self._digest_valid_steps(rack_id, valid_vecs)
        return RackDoseScore(
            rack_id=rack_id,
            valid_steps=valid_count,
            recommended_dose_mg_l=dose,
            raw_score_logit=logit,
            ema_fouling_index=ema_fouling,
            tmp_z_latest=tmp_z,
            sdi_z_latest=sdi_z,
            ec_z_latest=ec_z,
            ood_clamped=ood_rejected,
            frame_digest=digest,
        )

    @staticmethod
    def _masked_latest_zscore(series: Sequence[float], eps: float) -> float:
        n = len(series)
        if n < 2:
            return 0.0
        mean = 0.0
        m2 = 0.0
        for idx, val in enumerate(series, 1):
            delta = val - mean
            mean += delta / idx
            m2 += delta * (val - mean)
        var = max(m2 / n, 0.0)
        if var <= 1e-12:
            return 0.0
        std = math.sqrt(var + eps)
        return max(-6.0, min(6.0, (series[-1] - mean) / std))

    @staticmethod
    def _digest_valid_steps(rack_id: str, valid_vecs: Sequence[tuple[float, ...]]) -> str:
        canonical = json.dumps(
            {
                "rack_id": rack_id,
                "steps": [[round(x, 8) for x in vec] for vec in valid_vecs],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
