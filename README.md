> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 海水反渗透淡化推荐特征桥接与浊度断流兜底引擎 (`desal_ro_feats`)

面向海水反渗透（SWRO）水厂工艺员的纯 Python 3.11 标准库加药推荐特征组装、跨代膜压差契约桥接与浊度仪断流兜底后端引擎。

## 核心能力

- **点时间因果流守卫 (`ro_stream_guard`)**：统一归一化 `Z`/`+08:00` 时区时间戳至 UTC 毫秒，严格按半开区间 `[decision_ts - max_staleness, decision_ts)` 截断未来膜污染压差与同刻样本穿越。
- **跨代膜压差契约桥接 (`membrane_schema_bridge`)**：兼容 `v1_legacy_bar`、`v2_kpi_kpa`、`v3_fouling_comp` 三代传感器契约单位，使用 Tarjan 强连通分量与 Kahn 拓扑排序校验证衍生特征图无环，并按 `config_hash` 驱动缓存失效。
- **Welford 稳健统计 (`sdi_welford_stat`)**：单趟在线归约与 Chan 并行归约计算高偏置海水电导率与 SDI15 均值方差，将 `eps` 置于 `sqrt(var + eps)` 内部以防止常数冻结传感器的除零错误。
- **三级浊度仪断流兜底 (`turbidity_outage_fallback`)**：在线浊度仪 → 超滤产水（UF）代理回归 → 潮季历史基线表三级接管，并结合温度缩放概率校准与平移 LogSumExp Helmholtz 自由能拦截分布外异常脉冲。
- **批不变加药特征打包 (`dose_batch_packer`)**：变长膜组序列右填充与显式 `0/1` 掩码隔离，严格保证 `batch=1` 单条推理与混合补齐 `batch=N` 推理数值一致。
- **乐观锁契约库 (`desal_contract_vault`)**：基于 SQLite WAL + `BEGIN IMMEDIATE` 版本号乐观锁控制契约升版与回滚，广播 `config_hash` 失效事件至下游桥接、浊度兜底与审计账本；当 DB 路径不可写时自动退避到内存存储模式。
- **哈希链特征审计账本 (`permeate_feat_audit`)**：SHA-256 前后链接账本记录、篡改定位检验与 `fsync` + `os.replace` 原子 JSON 导出。
- **离线防穿越与漂移探针 (`desal_leak_probe`)**：空切片、全负样本零除保护、PR-AUC、ECE 与 PSI 分布漂移巡检。

## 快速运行

```bash
# 运行全部单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行正常工况流示例
PYTHONPATH=src python3 -m desal_ro_feats.cli demo

# 运行浊度断流与未来压差穿越拦截退化工况
PYTHONPATH=src python3 -m desal_ro_feats.cli degraded

# 启动 HTTP API 服务 (默认端口 8000，compose 映射 23318:8000)
PYTHONPATH=src python3 -m desal_ro_feats.server --host 0.0.0.0 --port 8000
```
