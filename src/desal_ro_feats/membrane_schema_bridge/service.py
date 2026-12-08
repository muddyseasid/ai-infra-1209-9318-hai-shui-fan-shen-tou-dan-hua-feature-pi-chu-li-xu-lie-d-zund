"""Multi-version SWRO schema bridge with Tarjan cycle detection and cache invalidation."""

from __future__ import annotations

from collections import deque
import math
from typing import Iterable

from .contracts import (
    BridgedFeatureFrame,
    FeatureDagSpec,
    FeatureGraphCycleError,
    RawMembraneSample,
    SchemaBridgeConfig,
    UnknownSchemaVersionError,
)


SUPPORTED_SCHEMAS = frozenset({"v1_legacy_bar", "v2_kpi_kpa", "v3_fouling_comp"})


class MembraneSchemaBridgeService:
    """Bridges multi-generation RO membrane telemetry into a unified feature contract."""

    def __init__(
        self,
        config: SchemaBridgeConfig,
        dag_spec: FeatureDagSpec | None = None,
    ) -> None:
        self.config = config
        self.dag_spec = dag_spec or FeatureDagSpec()
        self._eval_order = self.validate_and_toposort(self.dag_spec)
        self._cache: dict[tuple[str, str, str, str, float], BridgedFeatureFrame] = {}
        self.cache_hits = 0
        self.cache_misses = 0
        self.invalidation_count = 0

    def update_config(self, new_config: SchemaBridgeConfig, dag_spec: FeatureDagSpec | None = None) -> bool:
        """Rotate active contract config; purges stale cached frames if config_hash changed."""
        if dag_spec is not None:
            self._eval_order = self.validate_and_toposort(dag_spec)
            self.dag_spec = dag_spec
        if new_config.config_hash != self.config.config_hash or new_config.contract_version != self.config.contract_version:
            self.config = new_config
            self._cache.clear()
            self.invalidation_count += 1
            return True
        self.config = new_config
        return False

    @staticmethod
    def validate_and_toposort(dag_spec: FeatureDagSpec) -> tuple[str, ...]:
        """Detect cycles (Tarjan SCC + self-loops) and return Kahn topological order."""
        deps = dag_spec.dependencies
        all_nodes: set[str] = set(deps.keys())
        for upstreams in deps.values():
            all_nodes.update(upstreams)

        for node, upstreams in deps.items():
            if node in upstreams:
                raise FeatureGraphCycleError([node, node], f"ERR_FEATURE_DAG_CYCLE: self-loop on {node}")

        # Build forward edges: upstream -> downstream
        forward: dict[str, list[str]] = {node: [] for node in all_nodes}
        indegree: dict[str, int] = {node: 0 for node in all_nodes}
        for node, upstreams in deps.items():
            for up in upstreams:
                forward[up].append(node)
                indegree[node] += 1

        # Tarjan SCC on forward edges to locate any multi-node cycles deterministically
        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        sccs: list[list[str]] = []

        def strongconnect(v: str) -> None:
            nonlocal index_counter
            indices[v] = index_counter
            lowlink[v] = index_counter
            index_counter += 1
            stack.append(v)
            on_stack.add(v)
            for w in sorted(forward[v]):
                if w not in indices:
                    strongconnect(w)
                    lowlink[v] = min(lowlink[v], lowlink[w])
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], indices[w])
            if lowlink[v] == indices[v]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == v:
                        break
                if len(comp) > 1:
                    sccs.append(list(reversed(comp)))

        for node in sorted(all_nodes):
            if node not in indices:
                strongconnect(node)

        if sccs:
            cycle_nodes = set(sccs[0])
            cycle_path = MembraneSchemaBridgeService._extract_cycle_path(forward, cycle_nodes)
            raise FeatureGraphCycleError(cycle_path)

        # Kahn deterministic topological ordering
        queue = deque(sorted(n for n, deg in indegree.items() if deg == 0))
        order: list[str] = []
        while queue:
            cur = queue.popleft()
            order.append(cur)
            for nxt in sorted(forward[cur]):
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    queue.append(nxt)
        if len(order) != len(all_nodes):
            raise FeatureGraphCycleError(sorted(all_nodes - set(order)))
        return tuple(order)

    @staticmethod
    def _extract_cycle_path(forward: dict[str, list[str]], scc_nodes: set[str]) -> list[str]:
        start = min(scc_nodes)
        path = [start]
        visited = {start}

        def dfs(curr: str) -> list[str] | None:
            for nxt in sorted(forward[curr]):
                if nxt not in scc_nodes:
                    continue
                if nxt == start:
                    return path + [start]
                if nxt not in visited:
                    visited.add(nxt)
                    path.append(nxt)
                    res = dfs(nxt)
                    if res is not None:
                        return res
                    path.pop()
            return None

        found = dfs(start)
        return found if found is not None else sorted(scc_nodes) + [start]

    def bridge_sample(self, sample: RawMembraneSample) -> BridgedFeatureFrame:
        """Bridge a single membrane sample, hitting cache only if config_hash matches."""
        if sample.schema_rev not in SUPPORTED_SCHEMAS:
            raise UnknownSchemaVersionError(f"unsupported schema_rev: {sample.schema_rev}")

        cache_key = (
            sample.rack_id,
            sample.event_id,
            sample.schema_rev,
            self.config.config_hash,
            round(sample.turbidity_effective_ntu, 6),
        )
        cached = self._cache.get(cache_key)
        if cached is not None:
            self.cache_hits += 1
            return cached

        self.cache_misses += 1
        frame = self._compute_frame(sample)
        self._cache[cache_key] = frame
        return frame

    def bridge_batch(self, samples: Iterable[RawMembraneSample]) -> list[BridgedFeatureFrame]:
        """Bridge an iterable of samples under the current contract version."""
        return [self.bridge_sample(sample) for sample in samples]

    def _compute_frame(self, sample: RawMembraneSample) -> BridgedFeatureFrame:
        if sample.schema_rev == "v1_legacy_bar":
            tmp_kpa = sample.tmp_val * 100.0
            recovery_pct = sample.recovery_val * 100.0
            ec_us_cm = sample.ec_val * 1000.0
        elif sample.schema_rev == "v2_kpi_kpa":
            tmp_kpa = sample.tmp_val
            recovery_pct = sample.recovery_val
            ec_us_cm = sample.ec_val
        else:
            # v3 applies membrane compaction normalization factor to raw kPa readings
            factor = max(self.config.compaction_factor, 1e-6)
            tmp_kpa = sample.tmp_val / factor
            recovery_pct = sample.recovery_val
            ec_us_cm = sample.ec_val

        temp_kelvin = max(sample.temp_c + 273.15, 250.0)
        tcf = math.exp(2640.0 * (1.0 / 298.15 - 1.0 / temp_kelvin))

        computed: dict[str, float] = {}
        for node in self._eval_order:
            if node == "tmp_kpa_norm":
                computed[node] = tmp_kpa / 1200.0
            elif node == "recovery_pct_norm":
                computed[node] = (recovery_pct - self.config.recovery_target_pct) / 10.0
            elif node == "ec_us_cm_norm":
                computed[node] = ec_us_cm / 50000.0
            elif node == "turbidity_effective_ntu":
                computed[node] = sample.turbidity_effective_ntu
            elif node == "osmotic_margin_kpa":
                # Seawater osmotic pressure ~ 0.051 * EC_uS_cm / (1 - recovery)
                rec_frac = min(max(recovery_pct / 100.0, 0.05), 0.75)
                pi_avg_kpa = 0.038 * ec_us_cm * (1.0 / (1.0 - rec_frac)) * 0.5
                computed[node] = tmp_kpa - pi_avg_kpa * 0.45
            elif node == "specific_flux_lmh_bar":
                eff_bar = max(computed["osmotic_margin_kpa"] / 100.0, 0.5)
                computed[node] = (sample.permeate_flux_lmh / tcf) / eff_bar
            elif node == "fouling_resistance_index":
                flux = max(computed["specific_flux_lmh_bar"], 0.05)
                computed[node] = (
                    (tmp_kpa / 1200.0) * 0.55
                    + (sample.turbidity_effective_ntu / 20.0) * 0.30
                    + (1.2 / flux) * 0.15
                )
            elif node == "dosing_priority_signal":
                computed[node] = (
                    computed["fouling_resistance_index"] * 0.72
                    + max(computed["osmotic_margin_kpa"], 0.0) / 1500.0 * 0.28
                )

        bin_idx = self._bucket_index(tmp_kpa, self.config.tmp_bin_edges_kpa)
        return BridgedFeatureFrame(
            event_id=sample.event_id,
            rack_id=sample.rack_id,
            event_ts=sample.event_ts,
            source_schema_rev=sample.schema_rev,
            contract_version=self.config.contract_version,
            config_hash=self.config.config_hash,
            tmp_kpa=tmp_kpa,
            tmp_bin_index=bin_idx,
            recovery_pct=recovery_pct,
            ec_us_cm=ec_us_cm,
            sdi15=sample.sdi15,
            temp_c=sample.temp_c,
            tcf_factor=tcf,
            turbidity_effective_ntu=sample.turbidity_effective_ntu,
            osmotic_margin_kpa=computed.get("osmotic_margin_kpa", 0.0),
            specific_flux_lmh_bar=computed.get("specific_flux_lmh_bar", 0.0),
            fouling_resistance_index=computed.get("fouling_resistance_index", 0.0),
            dosing_priority_signal=computed.get("dosing_priority_signal", 0.0),
            eval_order=self._eval_order,
        )

    @staticmethod
    def _bucket_index(value: float, edges: tuple[float, ...]) -> int:
        idx = 0
        for edge in edges:
            if value >= edge:
                idx += 1
            else:
                break
        return idx
