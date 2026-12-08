"""End-to-end orchestration pipeline wiring all eight SWRO feature subsystems."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from desal_ro_feats.desal_contract_vault import (
    ConfigInvalidationEvent,
    ContractParameters,
    ContractSnapshot,
    ContractUpgradeRequest,
    DesalContractVaultService,
)
from desal_ro_feats.desal_db import DesalVaultStorage
from desal_ro_feats.desal_leak_probe import (
    DesalLeakProbeService,
    DriftProbeReport,
    ProbeConfig,
    SliceSample,
)
from desal_ro_feats.dose_batch_packer import (
    BatchPackConfig,
    DoseBatchPackerService,
    RackFeatureSequence,
    RackStepFeatures,
)
from desal_ro_feats.membrane_schema_bridge import (
    FeatureDagSpec,
    MembraneSchemaBridgeService,
    RawMembraneSample,
    SchemaBridgeConfig,
)
from desal_ro_feats.permeate_feat_audit import (
    AuditAppendRequest,
    ChainVerificationResult,
    PermeateFeatAuditService,
)
from desal_ro_feats.ro_stream_guard import (
    RoStreamGuardService,
    RoTelemetryEvent,
    StreamGuardPolicy,
)
from desal_ro_feats.sdi_welford_stat import SdiWelfordStatService, WelfordPolicy
from desal_ro_feats.turbidity_outage_fallback import (
    TurbidityOutageFallbackService,
    TurbidityOutagePolicy,
    TurbidityProbeInput,
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def load_json_file(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


class DesalFeaturePipeline:
    """Orchestrates SWRO point-in-time feature assembly, contract versioning, and audit."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        policy_path: str | Path | None = None,
        seed_path: str | Path | None = None,
    ) -> None:
        root = _repo_root()
        self.db_path = Path(db_path or os.environ.get("DESAL_VAULT_DB", "/tmp/desal_ro_vault.sqlite"))
        self.policy_path = Path(policy_path or os.environ.get("DESAL_POLICY_PATH", root / "configs" / "desal_ro_policy.json"))
        self.seed_path = Path(seed_path or os.environ.get("DESAL_SEED_PATH", root / "configs" / "desal_ro_seed.json"))

        self.policy_data = load_json_file(self.policy_path)
        self.seed_data = load_json_file(self.seed_path)

        self.storage = DesalVaultStorage(self.db_path)
        self.contract_vault = DesalContractVaultService(self.storage)

        seed_params = ContractParameters.from_dict(self.seed_data["parameters"])
        self.active_contract = self.contract_vault.seed_default_contract(
            contract_id=str(self.seed_data["contract_id"]),
            version=int(self.seed_data["initial_version"]),
            schema_rev=str(self.seed_data["schema_rev"]),
            effective_from_utc=str(self.seed_data["effective_from_utc"]),
            parameters=seed_params,
        )

        self.stream_guard = RoStreamGuardService(
            StreamGuardPolicy(max_staleness_sec=int(self.policy_data.get("max_staleness_sec", 900)))
        )
        self.welford_stat = SdiWelfordStatService(
            WelfordPolicy(eps=float(self.policy_data.get("welford_eps", 1e-8)))
        )

        dag_spec = FeatureDagSpec.from_mapping(self.policy_data["derived_feature_dag"])
        self.schema_bridge = MembraneSchemaBridgeService(
            config=self._build_bridge_config(self.active_contract),
            dag_spec=dag_spec,
        )
        self.turbidity_fallback = TurbidityOutageFallbackService(
            policy=self._build_turbidity_policy(self.active_contract)
        )
        self.audit_ledger = PermeateFeatAuditService(
            storage=self.storage,
            active_config_hash=self.active_contract.config_hash,
        )
        self.batch_packer = DoseBatchPackerService(self._build_batch_config())
        self.leak_probe = DesalLeakProbeService(self._build_probe_config())

        # Wire config_hash invalidation propagation to schema bridge, turbidity fallback, and audit ledger
        self.contract_vault.register_invalidation_listener(
            "membrane_schema_bridge",
            self._on_contract_rotated_bridge,
        )
        self.contract_vault.register_invalidation_listener(
            "turbidity_outage_fallback",
            self._on_contract_rotated_turbidity,
        )
        self.contract_vault.register_invalidation_listener(
            "permeate_feat_audit",
            self._on_contract_rotated_audit,
        )

    def _build_bridge_config(self, contract: ContractSnapshot) -> SchemaBridgeConfig:
        return SchemaBridgeConfig(
            contract_version=contract.version,
            config_hash=contract.config_hash,
            compaction_factor=contract.parameters.compaction_factor,
            tmp_bin_edges_kpa=contract.parameters.tmp_bin_edges_kpa,
            recovery_target_pct=contract.parameters.recovery_target_pct,
        )

    def _build_turbidity_policy(self, contract: ContractSnapshot) -> TurbidityOutagePolicy:
        tpol = self.policy_data["turbidity_policy"]
        return TurbidityOutagePolicy(
            config_hash=contract.config_hash,
            max_ntu_age_sec=int(tpol["max_ntu_age_sec"]),
            intake_min_ntu=float(tpol["intake_min_ntu"]),
            intake_max_ntu=float(tpol["intake_max_ntu"]),
            uf_proxy_gain=contract.parameters.uf_proxy_gain,
            uf_proxy_bias=contract.parameters.uf_proxy_bias,
            uf_max_ntu=float(tpol["uf_max_ntu"]),
            calibration_temperature=float(tpol["calibration_temperature"]),
            ood_energy_threshold=contract.parameters.ood_energy_threshold,
            ood_clamp_dose_mg_l=float(tpol["ood_clamp_dose_mg_l"]),
            tidal_season_baselines={k: float(v) for k, v in tpol["tidal_season_baselines"].items()},
        )

    def _build_batch_config(self) -> BatchPackConfig:
        dm = self.policy_data["dosing_model"]
        tpol = self.policy_data["turbidity_policy"]
        return BatchPackConfig(
            ema_alpha=float(dm["ema_alpha"]),
            base_dose_mg_l=float(dm["base_dose_mg_l"]),
            min_dose_mg_l=float(dm["min_dose_mg_l"]),
            max_dose_mg_l=float(dm["max_dose_mg_l"]),
            ood_clamp_dose_mg_l=float(tpol["ood_clamp_dose_mg_l"]),
            welford_eps=float(self.policy_data.get("welford_eps", 1e-8)),
            weights={k: float(v) for k, v in dm["weights"].items()},
        )

    def _build_probe_config(self) -> ProbeConfig:
        pt = self.policy_data["probe_thresholds"]
        return ProbeConfig(
            decision_threshold=float(pt["decision_threshold"]),
            max_psi=float(pt["max_psi"]),
            max_ece=float(pt["max_ece"]),
        )

    def _on_contract_rotated_bridge(self, snap: ContractSnapshot, _: ConfigInvalidationEvent) -> None:
        self.active_contract = snap
        self.schema_bridge.update_config(self._build_bridge_config(snap))

    def _on_contract_rotated_turbidity(self, snap: ContractSnapshot, _: ConfigInvalidationEvent) -> None:
        self.turbidity_fallback.update_policy(self._build_turbidity_policy(snap))

    def _on_contract_rotated_audit(self, snap: ContractSnapshot, _: ConfigInvalidationEvent) -> None:
        self.audit_ledger.rotate_config_hash(snap.config_hash)

    def assemble_dosing_frames(
        self,
        stream_payload: dict[str, Any],
        record_audit: bool = True,
    ) -> dict[str, Any]:
        """Run full causal guard -> turbidity fallback -> schema bridge -> Welford -> batch packing -> audit."""
        decision_ts = str(stream_payload["decision_ts"])
        rack_entries = stream_payload.get("racks", [])
        if not isinstance(rack_entries, list) or not rack_entries:
            raise ValueError("stream_payload.racks must be a non-empty list")

        sequences: list[RackFeatureSequence] = []
        rack_reports: list[dict[str, Any]] = []
        latest_turb_by_rack: dict[str, str] = {}

        for rack_obj in rack_entries:
            rack_id = str(rack_obj["rack_id"])
            schema_rev = str(rack_obj.get("schema_rev", self.active_contract.schema_rev))
            tidal_phase = str(rack_obj.get("tidal_phase", "spring_flood"))
            season = str(rack_obj.get("season", "monsoon"))
            raw_events = [
                RoTelemetryEvent.from_dict(ev, rack_id=rack_id, schema_rev=schema_rev, tidal_phase=tidal_phase, season=season)
                for ev in rack_obj.get("events", [])
            ]
            causal = self.stream_guard.filter_point_in_time(rack_id, decision_ts, raw_events)

            bridged_frames = []
            turb_resolutions = []
            rack_ood = False
            latest_tier = "TIER3_TIDAL_BASELINE"

            for ev in causal.admitted_events:
                tmp_est = ev.tmp_val * 100.0 if ev.schema_rev == "v1_legacy_bar" else ev.tmp_val
                turb_res = self.turbidity_fallback.resolve(
                    TurbidityProbeInput(
                        event_id=ev.event_id,
                        rack_id=rack_id,
                        decision_ts=decision_ts,
                        tidal_phase=ev.tidal_phase,
                        season=ev.season,
                        intake_ntu=ev.intake_ntu,
                        intake_status=ev.intake_status,
                        intake_ts=ev.intake_ts,
                        uf_permeate_ntu=ev.uf_permeate_ntu,
                        uf_status=ev.uf_status,
                        sdi15=ev.sdi15,
                        tmp_kpa_est=tmp_est,
                    )
                )
                turb_resolutions.append(turb_res)
                latest_tier = turb_res.tier
                if turb_res.ood_rejected:
                    rack_ood = True

                frame = self.schema_bridge.bridge_sample(
                    RawMembraneSample(
                        event_id=ev.event_id,
                        rack_id=rack_id,
                        event_ts=ev.event_ts,
                        schema_rev=ev.schema_rev,
                        tmp_val=ev.tmp_val,
                        recovery_val=ev.recovery_val,
                        ec_val=ev.ec_val,
                        sdi15=ev.sdi15,
                        temp_c=ev.temp_c,
                        permeate_flux_lmh=ev.permeate_flux_lmh,
                        turbidity_effective_ntu=turb_res.effective_ntu,
                    )
                )
                bridged_frames.append(frame)

            welford_bundle = self.welford_stat.summarize_rack_channels(
                rack_id=rack_id,
                tmp_series=[f.tmp_kpa for f in bridged_frames],
                sdi_series=[f.sdi15 for f in bridged_frames],
                ec_series=[f.ec_us_cm for f in bridged_frames],
                recovery_series=[f.recovery_pct for f in bridged_frames],
            )
            steps = tuple(
                RackStepFeatures(
                    event_id=f.event_id,
                    event_ts=f.event_ts,
                    tmp_kpa=f.tmp_kpa,
                    sdi15=f.sdi15,
                    ec_us_cm=f.ec_us_cm,
                    turbidity_effective_ntu=f.turbidity_effective_ntu,
                    fouling_resistance_index=f.fouling_resistance_index,
                    osmotic_margin_kpa=f.osmotic_margin_kpa,
                )
                for f in bridged_frames
            )
            sequences.append(
                RackFeatureSequence(
                    rack_id=rack_id,
                    steps=steps,
                    ood_rejected=rack_ood,
                    fallback_tier=latest_tier,
                )
            )
            latest_turb_by_rack[rack_id] = latest_tier
            rack_reports.append(
                {
                    "rack_id": rack_id,
                    "stream_guard": causal.to_summary_dict(),
                    "rejected_events": [
                        {"event_id": r.event_id, "reason_code": r.reason_code, "event_ts": r.event_ts}
                        for r in causal.rejected_records
                    ],
                    "turbidity_latest": None if not turb_resolutions else turb_resolutions[-1].to_dict(),
                    "welford_stats": welford_bundle.to_dict(),
                    "latest_bridged_frame": None if not bridged_frames else bridged_frames[-1].to_dict(),
                }
            )

        dose_scores = self.batch_packer.pack_and_score(sequences)
        audit_seq_ids: list[int] = []
        if record_audit:
            for score in dose_scores:
                row = self.audit_ledger.append_record(
                    AuditAppendRequest(
                        rack_id=score.rack_id,
                        decision_ts=decision_ts,
                        contract_version=self.active_contract.version,
                        config_hash=self.active_contract.config_hash,
                        fallback_tier=latest_turb_by_rack.get(score.rack_id, "UNKNOWN"),
                        dose_mg_l=score.recommended_dose_mg_l,
                        frame_digest=score.frame_digest,
                        metadata={"ood_clamped": score.ood_clamped, "valid_steps": score.valid_steps},
                    )
                )
                audit_seq_ids.append(row.seq_id)

        chain_status = self.audit_ledger.verify_chain()
        return {
            "decision_ts": decision_ts,
            "backend_mode": self.storage.backend_mode,
            "contract": self.active_contract.to_dict(),
            "racks": rack_reports,
            "dosing_recommendations": [s.to_dict() for s in dose_scores],
            "audit_seq_ids": audit_seq_ids,
            "audit_chain": chain_status.to_dict(),
            "invalidation_counts": {
                "schema_bridge": self.schema_bridge.invalidation_count,
                "turbidity_fallback": self.turbidity_fallback.invalidation_count,
                "audit_ledger": self.audit_ledger.invalidation_count,
            },
        }

    def upgrade_contract(
        self,
        expected_version: int,
        new_schema_rev: str,
        effective_from_utc: str,
        parameters: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute optimistic-lock contract upgrade and return invalidation report."""
        req = ContractUpgradeRequest(
            contract_id=self.active_contract.contract_id,
            expected_version=expected_version,
            new_schema_rev=new_schema_rev,
            effective_from_utc=effective_from_utc,
            parameters=ContractParameters.from_dict(parameters),
        )
        snap, event = self.contract_vault.upgrade_contract(req)
        return {"contract": snap.to_dict(), "invalidation_event": event.to_dict()}

    def rollback_contract(self, expected_version: int, target_version: int) -> dict[str, Any]:
        """Roll back active contract to a prior revision and invalidate downstream caches."""
        snap, event = self.contract_vault.rollback_contract(
            contract_id=self.active_contract.contract_id,
            expected_version=expected_version,
            target_version=target_version,
        )
        return {"contract": snap.to_dict(), "invalidation_event": event.to_dict()}

    def evaluate_benchmark(self, bench_payload: dict[str, Any]) -> DriftProbeReport:
        """Evaluate slice precision/recall/PR-AUC/ECE and PSI drift from benchmark payload."""
        baseline = [float(x) for x in bench_payload["baseline_scores"]]
        current = [float(x) for x in bench_payload["current_scores"]]
        slices_map = {
            name: [SliceSample(rack_id=str(it["rack_id"]), prob=float(it["prob"]), label=int(it["label"])) for it in items]
            for name, items in bench_payload["slices"].items()
        }
        return self.leak_probe.evaluate_suite(baseline, current, slices_map)

    def verify_audit_chain(self) -> ChainVerificationResult:
        """Verify SHA-256 hash chain integrity across stored audit records."""
        return self.audit_ledger.verify_chain()
