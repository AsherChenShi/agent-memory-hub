# 对标 Lumimax 四项公开基准的检索与冲突治理探索技术报告

本报告完整复盘 `agent-memory` 从“分析 Lumimax 公开榜单含金量”出发，到自建四项公开评测集基线、定位四大底层瓶颈、融合设计并落地 **DEN 证据网络 + NumPy 矩阵化 + 本地 ONNX 重排/NLI**，再到开展 **P0 / P1** 消融实验的全过程实测数据与工程经验总结。

---

## 1. 背景与评测集选型

公开企业级多模态 RAG 系统（如 Lumimax）的 8 项代表性评测覆盖了传统 RAG 的 5 个难点：零词汇重叠（`NoLiMa-32K`）、Top-10 全证据集齐与多跳桥接（`MultiHop-RAG`、`FRAMES`）、高噪冲突与同名歧义（`WildGraphBench`、`RAMDocs`）、图谱全局推理（`GraphRAG-Bench`）以及复杂视觉排版（`OpenDocVQA`、`ViDoSeek`）。

结合 `agent-memory` 纯文本 Markdown/Git 受治理记忆库的定位，我们在 `scripts/evaluate_lumimax_benchmarks.py` 中优先接入了最能检验检索与治理核心底座的 **4 项文本/多跳/冲突基准**（锁定 `seed=42`，每集分层抽取 `n=32` 题，配合数百至上万分块的非平凡干扰池，全程隔离临时库，无外部 LLM API Key，聚焦确定性检索与治理层）：

1. **MultiHop-RAG**（609 篇文档 / 9,627 分块）：考核 Top-10 能否集齐跨文档全部标准证据（`All-Evidence Hit@10`、`Evidence Recall@10`）。
2. **NoLiMa-32K**（32 篇 ~32K 长文 / 6,987 分块）：刻意抹除问题与针句的字面词汇重叠，考核精确原文坐标定位（`Recall@1/@5/@10`）。
3. **RAMDocs**（180 篇含支持、同名多义与误导文档）：考核多义源覆盖（`Gold Multi-Source Recall@10`）、误导污染控制（`Misinformation@10`）以及事实冲突对检出与同名消歧。
4. **FRAMES**（280 篇 Wikipedia / 11,316 分块，3 轮检索预算）：考核 2～15 篇跨文档多跳桥接召回（`All-Gold-Docs Hit@10`、`Doc Recall@10` 及 `3+ hop` 深跳分桶）。

---

## 2. 首轮摸底暴露出的四大架构瓶颈（`dd48f4a` 基线）

1. **同源分块霸占 Top-10（Chunk Crowding）**：在 `MultiHop-RAG` 上，把整篇切分为 9,627 个小块后，`All-Evidence Hit@10` 反而从整篇的 `53.12%` **暴跌至 `18.75%`**——同一篇高相关长文的多个相邻片段占满了前 10 槽位，把第 2、第 3 篇必备证据挤出 Top-10。
2. **384-Token 整文截断与零词汇重叠失效**：在 `NoLiMa-32K` 上，整篇入库因 `e5-small` 截断导致混合检索零增益（`12.50%`）；切块后 `BM25` 直接归零（`0.00%`），普通分块向量也仅达到 `Recall@1 = 3.12%`、`Recall@10 = 21.88%`。
3. **开放域事实冲突盲区**：既有规则极性扫描器在 `RAMDocs` 的 79 组自然语言事实冲突上检出为 **`0 / 79`（0%）**。
4. **纯 Python 循环扫描向量导致万级分块延迟飙升**：在 9,627～11,316 分块池中，逐条 SQLite BLOB 解包 + Python 余弦计算导致单次查询 `P50` 达到 `688 ms～1,178 ms`。

---

## 3. 全周期演进与配对实测结果总表

| 评测集与核心指标 | `dd48f4a` 旧基线 | DEN 初版（纯 Python 向量，无重排/NLI） | **+ NumPy 矩阵化（快轨 `den_hybrid_quota`）** | **P0 终版（早退 NLI + 预去重秩融合 Reranker）** | **P1 对比（`BAAI/bge-m3` 1024 维 INT8）** |
| :--- | ---: | ---: | ---: | ---: | ---: |
| **MultiHop-RAG** `All-Evidence Hit@10` | `18.75%` *(整篇 53.12%)* | `65.62%` | **`71.88%`** *(+53.13%)* | `68.75%` *(MRR `92.45%`)* | — |
| **MultiHop-RAG** `Evidence Recall@10` | `51.04%` | `88.80%` | **`91.15%`** | `89.84%` *(Official Hits `100%`)* | — |
| **MultiHop-RAG** 查询延迟 `P50 / P95` | `491 / 531 ms` | `1,178 / 1,463 ms` | **`178 / 317 ms`** *(6.6×)* | `2,351 / 2,721 ms` *(慢轨重排)* | — |
| **NoLiMa-32K** `Recall@1` / `Recall@10` | `3.12%` / `21.88%` | `34.38%` / `62.50%` | `34.38%` / `62.50%` | **`37.50%` / `68.75%`** *(12× @1)* | `28.12%` / `53.12%` *(-15.6%)* |
| **NoLiMa-32K** `MRR@10` / 快轨 `P50` | `6.81%` / `12.3 ms` | `41.55%` / `6.7 ms` | `41.55%` / **`5.9 ms`** | **`46.73%`** / `2,958 ms` *(慢轨)* | `36.59%` / `16.0 ms` |
| **FRAMES** 整体 `All-Gold Hit@10` / `Recall@10` | `59.38%` / `82.34%` | `93.75%` / `98.18%` | **`96.88%` / `99.22%`** | **`96.88%` / `99.22%`** | — |
| **FRAMES** `3+ hop` `All-Gold` / `Recall@10` | `43.75%` / `77.17%` | `87.50%` / `96.35%` | **`93.75%` / `98.44%`** | **`93.75%` / `98.44%`** | — |
| **FRAMES** 查询延迟 `P50 / P95` | `877 / 929 ms` | `689 / 2,438 ms` | **`123 / 237 ms`** *(5.6×–10.3×)* | — | — |
| **RAMDocs** `Recall@10` / `Misinfo@10` | `93.23%` / `12.29%` | `93.23%` / **`9.67%`** | `93.23%` / `12.29%` | **`93.23%` / `9.67%`** *(`@5` 升至 `92.19%`)* | `93.23%` / `9.67%` |
| **RAMDocs** 冲突对 `P / R / F1` | `0% / 0% / 0%` | `84.0% / 26.6% / 40.4%` *(仅规则槽)* | — | **`57.45% / 34.18% / 42.86%`** *(73.8s)* | **`65.79%`** `/ 31.65% / 42.74%` *(108.6s)* |

---

## 4. 四条高价值工程避坑与架构洞察

### 洞察 1：NumPy BLAS 矩阵化是最纯净的 6×–10× 提速杠杆
在 1 万级分块规模下，无需引入重型外部向量数据库：把 SQLite 里的单位向量 BLOB 缓存为连续 `np.float32` 矩阵并做单次 `active_mat @ q_mat.T` + `np.argpartition`，即可将 `MultiHop-RAG` P50 从 `1,178 ms` 压至 `178 ms`、`FRAMES` P95 从 `2,438 ms` 压至 `237 ms`，且保持零精度损失与零外部运维成本。

### 洞察 2：Cross-Encoder 重排绝不能“硬覆盖”多跳 RRF
激活 `jina-reranker-v2-base-multilingual`（267MB INT8 ONNX，热启动 3 对仅 `28 ms`）初期，直接按 Reranker 分数硬覆盖 Top-30 反而让 `NoLiMa-32K` `@1` 从 `34.38%` 跌至 `28.12%`、`MultiHop-RAG` 从 `71.88%` 跌至 `68.75%`。改为**多源预去重 Top-20 + 温和秩融合**（单源 Top-24 提高重排权重）后，`NoLiMa-32K` 立即跃升至 **`37.50% / 59.38% / 68.75%`**，`MultiHop-RAG` 慢轨延迟也下降了 24%。同时默认快轨保持 `use_reranker=False`，实现交互延迟与深查精度的最佳解耦。

### 洞察 3：动态 INT8 量化必须过正负例冒烟门禁（`mDeBERTa` 塌陷复盘）
`MoritzLaurer/mDeBERTa-v3-base-mnli-xnli` 官方 `onnx/model_quantized.onnx` 存在严重的动态 INT8 精度塌陷（明显矛盾对仅打分 `0.14–0.58`）；而 `onnxconverter-common` 转出的 DeBERTa FP16 触发了 Cast 节点类型冲突。切回无损 6 线程 FP32 ONNX 后，中英文矛盾打分稳定达 **`0.9988–0.9997`**、16 对仅 **`113.9 ms`**。配合正向早退（`>= 0.35` 才补反向）、单句聚焦与年代指纹消歧，成功把 `RAMDocs` 冲突检出从 `0/79` 提升至 `57.45%` 精确率（`F1 = 42.86%`），同时自动填满 `den_claim_spans.entailment_score` 引文验真分。

### 洞察 4：更大更贵的双塔模型不一定在所有场景都更强（`bge-m3` vs `e5-small`）
P1 实测中，`BAAI/bge-m3`（1024 维 INT8 ONNX）虽然余弦拉散度比 `e5-small` 宽 2.4×–3.3×、把 `RAMDocs` 冲突精确率进一步拉到 **`65.79%`**，但在 `NoLiMa-32K` 长段落暗线定位上反而跌了 **`-15.6%`**（`68.75% → 53.12%`）且建库慢 3 倍。根本原因在于 **`bge-m3` 的 CLS Pooling 容易被大段背景叙事冲淡单句暗线**，而 `e5-small` 的非对称 `query:/passage:` + `Mean Pooling` 对局部细节更敏感。因此最终决策是**默认保留 `multilingual-e5-small`**，同时在架构层保留 `AGENT_MEMORY_EMBEDDING_MODEL=bge-m3` 一键切换能力。

---

## 5. 复现与回归验证命令

```bash
# 1. 全量 DEN / NLI / 语义检索 / 时效冲突单元测试（50 项）
PYTHONPATH=scripts:tests python3 -m unittest -v \
  tests/test_memory_nli.py tests/test_den_ingest_and_dirty.py \
  tests/test_den_ranking_and_graph.py tests/test_den_compile_and_graph.py \
  tests/test_den_ranking_and_conflicts.py tests/test_den_export.py \
  tests/test_semantic_retrieval.py tests/test_memory_conflicts_temporal.py

# 2. Web Studio 前端路由与高亮测试 + 升级门禁
node tests/test_web_console.cjs
python3 scripts/validate_upgrade.py --portable

# 3. 四项公开基准配对复跑（隔离临时库）
PYTHONPATH=scripts uv run --with tiktoken==0.12.0 --with numpy \
  python3 scripts/evaluate_lumimax_benchmarks.py --den-only --limit 32 --seed 42 \
  --mode den_hybrid_quota --mode den_multihop
```
