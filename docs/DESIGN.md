# 海水反渗透淡化推荐特征桥接与浊度断流兜底引擎 设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐（线上特征版本兼容与兜底）
- 工程定位：面向海水反渗透（SWRO）加药推荐特征流的多代契约桥接、因果截断、浊度仪三级断流兜底与 SHA-256 哈希链审计后端系统，完全基于 Python 3.11 标准库实现。
- 目标场景：水厂工艺员在膜组传感版本混跑、进水浊度仪断流或数据延迟乱序条件下，稳定产出无未来跨膜压差穿越、经潮季基线校验且批不变的抗垢剂加药特征帧。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `ro_stream_guard` | 点时间因果过滤、UTC 归一化与未来压差截断 | `RoStreamGuardService.filter_point_in_time` | `src/desal_ro_feats/ro_stream_guard/service.py` | `tests/test_ro_stream_guard.py` |
| `membrane_schema_bridge` | 三代 TMP/回收率单位桥接、Tarjan 环检与缓存失效 | `MembraneSchemaBridgeService.bridge_sample` | `src/desal_ro_feats/membrane_schema_bridge/service.py` | `tests/test_membrane_schema_bridge.py` |
| `sdi_welford_stat` | Welford 单趟与 Chan 并行稳健方差计算 | `SdiWelfordStatService.summarize_rack_channels` | `src/desal_ro_feats/sdi_welford_stat/service.py` | `tests/test_sdi_welford_stat.py` |
| `turbidity_outage_fallback` | 浊度仪三级断流接管、温度缩放校准与 OOD 拒识 | `TurbidityOutageFallbackService.resolve` | `src/desal_ro_feats/turbidity_outage_fallback/service.py` | `tests/test_turbidity_outage_fallback.py` |
| `dose_batch_packer` | 混合变长掩码打包与批不变抗垢剂评分 | `DoseBatchPackerService.pack_and_score` | `src/desal_ro_feats/dose_batch_packer/service.py` | `tests/test_dose_batch_packer.py` |
| `desal_contract_vault` | SQLite WAL 乐观锁升版/回滚与 `config_hash` 广播 | `POST /api/contracts/upgrade` / `rollback` | `src/desal_ro_feats/desal_contract_vault/service.py` | `tests/test_desal_contract_vault.py` |
| `permeate_feat_audit` | SHA-256 哈希链审计、篡改定位与原子 JSON 导出 | `POST /api/audit/verify` / `CLI verify-ledger` | `src/desal_ro_feats/permeate_feat_audit/service.py` | `tests/test_permeate_feat_audit.py` |
| `desal_leak_probe` | 空/全负切片零除保护、PR-AUC、ECE 与 PSI 漂移巡检 | `POST /api/probe/evaluate` / `CLI probe-leak` | `src/desal_ro_feats/desal_leak_probe/service.py` | `tests/test_desal_leak_probe.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 未来压差与同刻样本穿越 | 将决策时刻后的膜污染 TMP 混入当前特征 | 统一归约至 UTC 毫秒，严格按 `[t0, decision_ts)` 半开窗截断 | `src/desal_ro_feats/ro_stream_guard/service.py` | `tests/test_ro_stream_guard.py::TestRoStreamGuard::test_future_tmp_leak_blocked_and_invariant` |
| 衍生特征计算图成环 | 拓扑排序或递归求值陷入死循环 | 执行 Tarjan SCC 与自环检测，发现环即报错并输出环路径 | `src/desal_ro_feats/membrane_schema_bridge/service.py` | `tests/test_membrane_schema_bridge.py::TestMembraneSchemaBridge::test_tarjan_detects_three_node_cycle_with_path` |
| 高偏置电导率与零方差传感 | 平方差展开灾难性抵消或冻结通道除零 | Welford 在线归约并将 `eps` 置于 `sqrt(var + eps)` 内部 | `src/desal_ro_feats/sdi_welford_stat/service.py` | `tests/test_sdi_welford_stat.py::TestSdiWelfordStat::test_high_offset_conductivity_resists_cancellation` |
| 浊度仪断流与分布外噪点 | 缺失值导致评分崩溃或极端噪声高置信放行 | 三级渐进兜底结合平移 LogSumExp Helmholtz 能量 OOD 门限限幅 | `src/desal_ro_feats/turbidity_outage_fallback/service.py` | `tests/test_turbidity_outage_fallback.py::TestTurbidityOutageFallback::test_ood_excursion_rejected_and_confidence_clamped` |
| 混合变长膜组序列拼批 | 补齐零位污染批次统计致单条与拼批不一致 | 逐行按 `valid_mask` 独立计算因果 EMA 与样本内归一化 | `src/desal_ro_feats/dose_batch_packer/service.py` | `tests/test_dose_batch_packer.py::TestDoseBatchPacker::test_batch_invariance_batch1_equals_mixed_padded_batch_n` |
| 并发契约陈旧提交与缓存复用 | 过期版本号覆盖新契约或下游沿用旧 `config_hash` 特征 | SQLite `BEGIN IMMEDIATE` 校验 `expected_version` 并广播失效事件 | `src/desal_ro_feats/desal_contract_vault/service.py` | `tests/test_desal_contract_vault.py::TestDesalContractVault::test_stale_commit_rejected_by_optimistic_lock` |
| 空切片与全负样本评估 | 计算精确率/召回率/PR-AUC 时触发 `ZeroDivisionError` | 显式划分 `EMPTY_SLICE` 与 `ALL_NEGATIVE_NO_POSITIVES` 状态码 | `src/desal_ro_feats/desal_leak_probe/service.py` | `tests/test_desal_leak_probe.py::TestDesalLeakProbe::test_all_negative_slice_protected_against_zero_positives` |

## 4. 核心一致性与工程不变式
- **版本单调与配置传播一致性**：每次契约升版或回滚都通过 `BEGIN IMMEDIATE` 事务将 `version` 单调递增并重算规范化 SHA-256 `config_hash`，随后同步通知 `membrane_schema_bridge`、`turbidity_outage_fallback` 与 `permeate_feat_audit` 清空陈旧缓存。
- **批不变性与时间确定性**：同一膜组在 `batch=1` 与任意混长 `batch=N` 下输出完全一致的 `recommended_dose_mg_l` 与 `frame_digest`；对决策时刻之后的数据执行追加或篡改，不影响已截断时间窗的特征结果。

## 5. 当前范围与运行边界
- 纯 Python 3.11 标准库离线自足运行，不依赖第三方科学计算包或外部数据库服务。
- 当 `DESAL_VAULT_DB` 指向不可写路径时，存储层自动切换为 `memory_fallback` 模式继续提供契约校验与哈希链验证，但进程退出后不保留落盘状态。
