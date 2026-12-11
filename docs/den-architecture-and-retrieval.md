# DEN 证据网络、混合精排与双轨冲突治理技术文档

本文档记录 `agent-memory` 新增的 **DEN（Deep Evidence Network，深层证据网络）** 架构、SQLite `v17` 派生存储模型、NumPy BLAS 向量矩阵加速、本地离线 Cross-Encoder 重排与 NLI 跨编码器集成、双轨冲突治理、MCP/CLI/Studio 入口以及可复核证据包导出机制。

> **核心不变量**：`Markdown / Git` 始终是权威真相源；SQLite（`index.sqlite`）为可随时无模型重建的派生索引；所有正式记忆变更继续走 `inbox/proposals/` 与人工审批流；默认快轨（`context_pack` 与默认 `memory.search`）的延迟和输出预算保持零退化。

---

## 1. 总体架构与快慢双轨设计

```mermaid
flowchart TD
    subgraph Sources["原料与真相源层 (Disk / Git)"]
        ZA["Zone A: wiki/*.md 正式记忆卡片"]
        ZB["Zone B: MD / HTML / PDF + sources/den/<project>/*.spans.jsonl"]
        SNAP["磁盘编译快照 (*.compiled.json, 支持无模型重建)"]
    end

    subgraph Index["SQLite 可重建派生索引 (Schema v17)"]
        FAST_TBL["快轨表: memories / memory_fts / memory_embeddings"]
        SPAN_TBL["证据分段: den_sources + evidence_spans (contextual_prefix + quote_hash)"]
        VEC_TBL["分段检索: evidence_spans_fts + evidence_span_embeddings"]
        CLAIM_TBL["统一断言与图: memory_claims + den_claim_spans + den_entities + den_relations + den_homonyms"]
    end

    subgraph Query["快慢双轨检索与精排漏斗"]
        FAST["快轨: memory.context_pack / memory.search (默认卡片级)"]
        SEED["慢轨四路鉴权种子: 章节目录 + Span BM25 + NumPy BLAS 矩阵向量 + 实体别名"]
        FOLD["同源同章相邻折叠 + 源级先验融合 + 跨源软配额 (默认每源 2 块)"]
        RERANK["可选本地 Cross-Encoder 预去重秩融合 (use_reranker=True)"]
        GRAPH["1-Hop 授权边提权 + WITH RECURSIVE 限深防环逐跳验权深查"]
    end

    subgraph Gov["双轨治理与交付"]
        SYNC["同步规则轨: 作用域 / 时效 / 权威裁决 + 条款替代/修订/例外对照"]
        ASYNC["异步事实轨: 离线事实槽 + E5/图谱剪枝 + 双向 ONNX NLI 冲突/引文验真"]
        OUT["MCP (memory.den_*) / CLI (den) / Studio 原文分屏高亮 / MD·HTML·PPTX 导出"]
    end

    ZA --> FAST_TBL --> FAST
    ZB --> SPAN_TBL --> VEC_TBL --> SEED
    SNAP --> CLAIM_TBL --> SEED
    SEED --> FOLD --> RERANK --> GRAPH --> SYNC --> OUT
    CLAIM_TBL --> ASYNC --> ZA
```

---

## 2. 模块清单与职责划分

| 模块路径 | 核心职责 |
| :--- | :--- |
| `scripts/memory_den.py` | 定义 SQLite Schema `v17`（`den_sources`、`evidence_spans`、`evidence_spans_fts`、`evidence_span_embeddings`、`memory_claims`、`den_claim_spans`、`den_card_claims`、`den_entities`、`den_events`、`den_relations`、`den_homonyms`、`den_replay`）、引文规范化哈希与无模型磁盘快照重放器。 |
| `scripts/memory_den_ingest.py` | 多格式轻量解析（MD/TXT 行号与章节栈、HTML 标准库去噪、PDF `pypdf`/macOS Quartz 与扫描页 `ocr_required` 提示）、开放协议 `.spans.jsonl` 导入、`contextual_prefix`（`title \| topic \| section_path`）构造，以及修订/替代时沿 `span → claim → card` 精准标脏。 |
| `scripts/memory_embeddings.py` & `scripts/memory_embedding_worker.py` | 支持双塔模型动态规格（默认 `intfloat/multilingual-e5-small` 384 维 Mean Pooling，按需通过 `AGENT_MEMORY_EMBEDDING_MODEL=bge-m3` 切 `BAAI/bge-m3` 1024 维 CLS Pooling）；新增线程安全 LRU **NumPy BLAS 矩阵缓存** `rank_span_vectors`（无 NumPy 自动回退纯 Python）与批量 `sync_span_embeddings`。 |
| `scripts/memory_reranker.py` | 严格离线可插拔 `LocalReranker`（默认自动发现 `indexes/vectors/jina-reranker-v2-base-multilingual` 或 `bge-reranker-v2-m3`，`AGENT_MEMORY_RERANKER_MODEL=off` 可显式关闭），强制 `HF_HUB_OFFLINE=1`、按长度分桶批处理、超时/缺资产零报错回退。 |
| `scripts/memory_den_query.py` | 四路前置鉴权召回、同源同章折叠、源先验融合、预去重（多源 Top-20 每源 ≤2 / 单源 Top-24）+ RRF/Reranker 温和秩融合、跨源软配额（单源深查放开）、1-Hop 授权提权、`WITH RECURSIVE` 定界防环逐跳验权遍历与 `compare_clauses` 条款对照。 |
| `scripts/memory_den_claims.py` & `scripts/memory_den_compile.py` | 三态双模编译（`prepare \| run \| commit`）、`local-private` 隐私门禁、引文哈希核验、离线确定性事实槽回退抽取，以及调用本地 NLI 持久化 `den_claim_spans.entailment_score`。 |
| `scripts/memory_nli.py` | 严格离线 ONNX NLI 跨编码器（`mDeBERTa-v3-base-mnli-xnli`，6 线程 CPU / 可选 `CoreMLExecutionProvider`），实现正向早退（`early_exit_threshold=0.35`）双向矛盾打分与引文 `entailment` 验真。 |
| `scripts/memory_conflicts.py` | 保留同步规则极性/时效/权威裁决；新增 `find_claim_conflicts`（结构化事实槽 + 同实体跨谓词 NLI 校验）与 `find_nli_span_conflicts`（E5/图谱同实体剪枝 + 括号/地名/序数词/年代指纹消歧 + 单句聚焦双向 NLI）。 |
| `scripts/memory_den_export.py` | 导出前二次逐引用鉴权，支持带定位脚注的 `MD`、零外部 CDN 单文件交互高亮 `HTML`，以及纯标准库 `zipfile + ElementTree` 生成的 OOXML `PPTX`（含每页证据页脚与末页边界/冲突说明页）。 |
| `scripts/memory_web.py` & `web/{studio.js,index.html,styles.css}` | 新增 `GET /api/den/span` 与 `GET /api/den/card-evidence`（走 `_session()` 与逐对象 `authorize`），在 Studio 卡片上呈现证据健康徽章（`Verified / Stale-Dirty / Contested`）与右侧原文分屏高亮抽屉。 |

---

## 3. 关键工程机制说明

### 3.1 向量矩阵缓存与多模型规格
- **缓存失效键**：`(_db_identity(conn), model_name, source_hashes_digest, rowcount, max_rowid)`，仅需两次极轻 SQLite 查询（`< 0.3 ms`）。
- **单次 BLAS 矩阵乘**：将授权分块向量零拷贝拼装为连续 `np.float32` 矩阵 `(N, D)`，多查询向量（原问题 + 多跳 `facets`）拼成 `(Q, D)`，一次 `active_mat @ q_mat.T` + `np.argpartition` 输出精确 Top-K。
- **模型切换环境变量**：
  - `AGENT_MEMORY_EMBEDDING_MODEL` 设为 `multilingual-e5-small`（默认，384 维，非对称 `query:/passage:` + Mean Pooling）
  - `AGENT_MEMORY_EMBEDDING_MODEL` 设为 `bge-m3`（可选，1024 维，2048-token 单次编码 + CLS Pooling）

### 3.2 Reranker 预去重秩融合与快慢分流
- **避免硬覆盖 RRF**：直接用单查询 Reranker 分数覆盖原排序会冲掉多跳 `facets` 与源级先验。现改为对 shortlist 做温和秩融合：
  - 多源查询：按每源 ≤2 块预去重凑 Top-20，`w_rrf=1.00, w_rerank=1.05, k=12.0`；
  - 单文档深查（指定 `source_id`）：保留 Top-24，`w_rrf=0.70, w_rerank=1.35, k=10.0`。
- **快慢分流**：`memory.den_query` 默认 `use_reranker=False`（日常交互走纯 NumPy 矩阵化，约 `120–180 ms`）；深查场景显式传 `use_reranker=True` 启用本地 Jina Reranker。

### 3.3 离线 NLI 早退与隐私边界
- **正向早退（Early-Exit）**：`score_contradiction_pairs` 先批量算正向 `(A, B)`，仅对 `contradiction >= 0.35` 的疑似对补跑反向 `(B, A)`，在现行双向门限（`min_contradiction >= 0.45`）下数学等价且零精度损失。
- **隐私红线**：`visibility = 'local-private'` 的材料在非确证本地离线后端时仅返回不透明快照 ID（`pending_local`），绝不向云端模型或未授权宿主泄漏原文与图结构；`den_card_claims.memory_id` 采用逻辑关联，避免 `index_file` 重建卡片时触发级联误删。

---

## 4. MCP 工具与 CLI 接口速查

### MCP 工具（`bin/agent-memory-mcp`）
- 读工具（逐对象鉴权）：`memory.den_query`（支持 `project, question, max_hops, per_source, source_id, as_of, use_reranker`）、`memory.den_compare`；
- 写/编译/导出工具：`memory.den_ingest`、`memory.den_compile`（`action=prepare|run|commit`，兼容别名 `memory.den_compile_commit`）、`memory.den_export`；
- 快轨兼容扩展：`memory.search` 新增默认关闭的可选参数 `include_evidence_spans: bool = False`。

### CLI 子命令（`bin/agent-memory-cli`）
```bash
# 导入文档并支持修订替代标脏
agent-memory-cli den ingest <path> --project <p> [--effective-date YYYY-MM-DD] [--supersedes <src_id>]

# 三态编译与冲突待审提案生成
agent-memory-cli den compile --project <p> [--source <src_id>] [--action prepare|run|commit] [--generate-proposals]

# 状态查看、深查与条款对照
agent-memory-cli den status --project <p>
agent-memory-cli den query "<question>" --project <p> [--max-hops 3] [--per-source 2] [--source <src_id>]
agent-memory-cli den compare "<topic>" --project <p>

# 多格式可复核证据包导出
agent-memory-cli den export --project <p> --query "<question>" --format md|html|pptx --out <file>
```

---

## 5. 可选离线模型资产放置路径（均已被 `.gitignore` 忽略）

- 默认双塔向量：`indexes/vectors/multilingual-e5-small/{model.onnx,tokenizer.json}`
- 可选长窗双塔：`indexes/vectors/bge-m3/{model.onnx,tokenizer.json,config.json}`
- 可选本地重排：`indexes/vectors/jina-reranker-v2-base-multilingual/{model.onnx,tokenizer.json,config.json}`
- 可选本地 NLI：`indexes/vectors/mdeberta-v3-base-mnli-xnli/{model.onnx,tokenizer.json,config.json}`（须使用无损 FP32 `model.onnx`，不可用官方塌陷的 `model_quantized.onnx`）
