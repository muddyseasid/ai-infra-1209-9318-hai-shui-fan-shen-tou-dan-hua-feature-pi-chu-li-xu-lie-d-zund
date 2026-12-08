# `desal_ro_feats` 接口与数学规格说明

## 1. 数据契约与单位规范

| 契约代号 | TMP 原始单位 | 换算至 `tmp_kpa` 公式 | 回收率单位 | 换算至 `recovery_pct` | 电导率单位 | 换算至 `ec_us_cm` |
|---|---|---|---|---|---|---|
| `v1_legacy_bar` | `bar` | `tmp_val * 100.0` | `ratio (0..1)` | `recovery_val * 100.0` | `mS/cm` | `ec_val * 1000.0` |
| `v2_kpi_kpa` | `kPa` | `tmp_val` | `pct (0..100)` | `recovery_val` | `uS/cm` | `ec_val` |
| `v3_fouling_comp` | `kPa` | `tmp_val / compaction_factor` | `pct (0..100)` | `recovery_val` | `uS/cm` | `ec_val` |

## 2. 核心数学公式与数值容限

1. **半开因果窗口**：
   - 仅当 `decision_ts_ms - max_staleness_ms <= event_ts_ms < decision_ts_ms` 时准入样本。
   - `event_ts_ms > decision_ts_ms` 记 `FUTURE_TMP_LEAK`；`event_ts_ms == decision_ts_ms` 记 `SAME_TICK_LEAK`。
2. **Welford 在线归约**：
   - 递推更新：`delta = x - mean_k-1`，`mean_k = mean_k-1 + delta / k`，`m2_k = m2_k-1 + delta * (x - mean_k)`。
   - 标准差：`stddev = sqrt(max(m2 / N, 0.0) + eps)`，其中默认 `eps = 1e-8`。
   - 相对 50 位 `Decimal` 参考实现的绝对误差 `< 1e-9`。
3. **三级浊度兜底与 Helmholtz 能量 OOD 门限**：
   - Tier 1 (`TIER1_ONLINE_NEPHELO`)：`intake_status == "ONLINE"`、读数在 `[0, 200]` NTU 且年龄 `<= max_ntu_age_sec`。
   - Tier 2 (`TIER2_UF_PERMEATE_PROXY`)：`uf_status == "ONLINE"` 时按 `effective_ntu = uf_proxy_gain * uf_permeate_ntu + uf_proxy_bias`。
   - Tier 3 (`TIER3_TIDAL_BASELINE`)：按 `(tidal_phase, season)` 查历史潮季基线表。
   - 平移 LogSumExp：`LSE(z) = m + log(sum_i exp(z_i - m))`，`m = max(z)`；Helmholtz 能量 `E(x) = -T * LSE(z / T)`。若 `E(x) > ood_energy_threshold` 或物理指标越界，置 `ood_rejected = true` 并将加药量限幅至 `ood_clamp_dose_mg_l`。
4. **批不变性容限**：
   - `batch=1` 与混合补齐 `batch=N` 对应同一膜组的 `recommended_dose_mg_l` 绝对误差 `< 1e-12`，且 `frame_digest` 完全一致。
5. **切片评估与 PSI**：
   - 人口稳定性指数：`PSI = sum_b (q_b - p_b) * ln(q_b / p_b)`，其中 `p_b, q_b >= 1e-9`。

## 3. 错误码与退化状态码

| 代码 | 触发条件 | 处理语义 |
|---|---|---|
| `FUTURE_TMP_LEAK` | 遥测时间戳晚于 `decision_ts` | 丢弃并计入 `rejected_records` |
| `SAME_TICK_LEAK` | 遥测时间戳等于 `decision_ts` | 半开窗截断，防止同刻泄漏 |
| `STALE_TELEMETRY_WINDOW` | 遥测距今超过 `max_staleness_sec` | 丢弃过期窗口样本 |
| `ERR_FEATURE_DAG_CYCLE` | 衍生特征图存在自环或强连通环 | 拒绝加载配置并输出环路径 |
| `TURB_OOD_EXCURSION` | 自由能或物理量超出在分布包络 | 限幅置信度与加药上限 |
| `ERR_STALE_CONTRACT_VERSION` | 契约升版/回滚期望版本与当前头不一致 | HTTP 返回 `409 Conflict`，CLI 返回退出码 `2` |
| `ERR_LEDGER_ENTRY_TAMPERED` | 账本条目内容重算 SHA-256 与记录不符 | 校验失败并定位 `broken_seq_id` |
| `EMPTY_SLICE` / `ALL_NEGATIVE_NO_POSITIVES` | 离线切片样本数为 0 或无正样本 | 归零指标并显式标记状态，禁止除零 |

## 4. HTTP JSON API 与 CLI 规范

- `GET /healthz`：返回服务状态、存储模式（`sqlite_wal` / `memory_fallback`）、当前契约版本与 `config_hash`。
- `GET /routes`：返回全量已注册路由清单。
- `GET /api/contracts`：返回当前生效契约及所有历史修订版本。
- `POST /api/pipeline/assemble`：组装加药推荐特征帧；请求体格式错误或非法 JSON 返回 HTTP `400`。
- `POST /api/contracts/upgrade`：携带 `expected_version` 发起乐观锁升版，并广播失效事件；版本冲突返回 HTTP `409`。
- `POST /api/contracts/rollback`：回滚至历史版本并推进单调版本号。
- `POST /api/audit/verify`：验证哈希链完整性并返回当前 `config_hash` 周期统计。
- `POST /api/probe/evaluate`：运行离线切片指标与 PSI 漂移评测。
- CLI 子命令：`demo`、`degraded`、`upgrade-contract`、`rollback-contract`、`probe-leak`、`verify-ledger`。
