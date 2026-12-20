# Agent Memory Hub

[![CI](https://github.com/AsherChenShi/agent-memory-hub/actions/workflows/ci.yml/badge.svg)](https://github.com/AsherChenShi/agent-memory-hub/actions/workflows/ci.yml)
[![License: AGPL-3.0 + Commercial](https://img.shields.io/badge/License-AGPL--3.0%20%2B%20Commercial-blue.svg)](LICENSE)
[![Python: Stdlib Only](https://img.shields.io/badge/Python-Stdlib%20Zero--Dep-3776AB.svg)](bin/agent-memory-mcp)

[English](README.md) | **简体中文**

**Git for Agent Memory** —— 本地优先、跨 Agent 通用、可人工审计的记忆与上下文治理层，支持 **Codex**、**Claude Code**、**Antigravity**、**Gemini CLI**、**WorkBuddy**、**WorkBuddy AI** 和其他 MCP 客户端共享同一份真源记忆。

把长期记忆从各家 AI 工具的封闭黑盒中解放出来，落到你自己掌控的 Markdown + Git 仓库里：一次沉淀、全端通过 MCP 召回，Agent 只能提案，人类掌握批准权，密钥永不入库。

**V1.2 Clean Core** 默认使用 SQLite FTS5 原生加权索引检索中日韩文字与英文，单次组装上下文。项目范围冲突时拒绝访问，硬规则无法完整纳入时提示停止。可按需开启[带保护检查的 Git 根目录自动登记](docs/usage.md#workspace-registration)。中文 Web 治理台同步显示项目登记、范围预览和规则阻断原因。

```text
Agent 自带记忆      = L1 缓存       （厂商本地、随时可丢弃）
Agent Memory Hub    = 唯一真源      （Markdown + Git —— 可读、可 diff、可回滚）
MCP 协议            = 跨端统一接口   （29 个标准工具 · stdio NDJSON + Content-Length）
SQLite FTS5 + DEN   = 派生检索索引   （随时可删可重建，含分段/断言/NumPy BLAS 向量缓存）
```

## 安装试用

```bash
curl -fsSL https://raw.githubusercontent.com/AsherChenShi/agent-memory-hub/main/install.sh | bash
```

[三步试用指南](docs/quickstart.md) · [离线安装包](https://github.com/AsherChenShi/agent-memory-hub/releases/latest)

## 30 秒终端演示

![Agent Memory Hub 30 秒演示](docs/assets/demo.gif)

## 架构与信任边界

![Agent Memory Hub 架构图](docs/assets/architecture.zh-CN.svg)

> **当前能力** —— 已打通多 Agent MCP 记忆中枢（Codex、Claude Code、Antigravity 全局插件与会话级去重自动召回钩子、Gemini CLI、WorkBuddy、WorkBuddy AI，以及 ChatGPT / Gemini Web 最小权限公开只读沙箱）、**DEN 深层证据网络**（带锚点/引文哈希/脏标传导的长文档分段检索、**NumPy BLAS 向量矩阵加速 6×–10×**、可选本地离线 ONNX 重排与 NLI 冲突/引文验真、以及 `MD/HTML/PPTX` 可复核导出）、跨平台 `SecretBackend`（macOS Keychain、Linux `libsecret`、1Password CLI、显式 `isolated-env`）、受控写入与四重物理门禁自动审批、Dreaming 离线增量整理、绑定接收方的 Workboard 回执、Telegram / 飞书长连接 / 微信 ClawBot 采集网关，以及 macOS + Linux 双平台 CI。
>
> **诚实边界：** 仓库内的合成集与留出集基准用于验证候选召回与策略隔离，尚不等同于真实生产研发任务的端到端质量收益，后者仍需持续实测。公开分发隐私边界见 [public-distribution.md](docs/public-distribution.md)。

---

## 为什么选择 Agent Memory Hub？

- **你真正拥有记忆真源。** 纯文本 Markdown + Git 存储——人类可读、可 `git diff`、可一键回滚、可跨模型与跨 IDE 自由迁移。
- **一份记忆，所有 Agent 共享。** 内置 **Codex**、**Claude Code**、**Antigravity（IDE / App / `agy` CLI）**、**Gemini CLI**、**WorkBuddy** 与 **WorkBuddy AI** 的权限策略、启动规则同步与派生导出；同时将 **ChatGPT** 与 **Gemini App/Web** 严格隔离为公开只读。
- **治理先于炫技。** Agent *只能提案*，人类 *掌握批准权*。外部抓取网页与原始会话记录被物理隔离在 Zone B，绝不会静默升格为长期规则。
- **仓库零明文凭据。** 真实密钥保存在所配置的机密信息后端中（`macos-keychain`、`linux-libsecret`、`1password-cli` 或显式 `isolated-env`），Git 仓库仅保留引用指针。
- **Python 标准库零外部依赖。** 核心 MCP 服务、CLI、SQLite FTS5 索引器、策略引擎与密钥扫描器仅依赖 Python 标准库即可运行。

---

## 已支持的 Agent 与访问策略

运行时由 [`policies/agent-permissions.yaml`](policies/agent-permissions.yaml) 强制执行（Fail-Closed 默认拒绝）：

| Agent | 角色定位 | 允许范围（Scopes） | 最高敏感度 | 写入模式 | 远程 Dreaming | 启动规则与集成方式 |
|---|---|---|---|---|---|---|
| **Codex** (`codex`) | 日常主力编码 Agent | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `true`（显式授权） | `exports/codex/AGENTS.md` + `startup sync` |
| **Claude Code** (`claude_code`) | 日常主力编码 Agent | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `false` | `exports/claude/CLAUDE.md` + `CLAUDE.md` |
| **Antigravity** (`antigravity`, `agy`) | 日常主力 Agent IDE / App / CLI | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `false` | `startup plugin-sync`（`~/.gemini/config/plugins/agent-memory/`，含 `PreInvocation` 自动召回钩子） |
| **Gemini CLI** (`gemini_cli`) | 日常主力终端编码 Agent | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `false` | `startup sync --agent gemini` + `startup gemini-mcp-sync` |
| **WorkBuddy / WorkBuddy AI** (`workbuddy`) | 桌面编码与办公 Agent | `global, project, repo` | `local-private` (`reference_only`) | `proposal_only` | `false` | `startup workbuddy-sync` + `UserPromptSubmit` 自动召回钩子 |
| **ChatGPT** (`chatgpt`) | 低权限通用调研对话端 | `global` | `public`（更高敏感度拒绝） | `none`（运行时拒绝） | `true` | 默认不导出 |
| **Gemini App/Web** (`gemini`) | 低权限多模态对话端 | `global` | `public`（更高敏感度拒绝） | `none`（运行时拒绝） | `true` | 默认不导出 |
| **Hermes / OpenClaw** | 候选本地自动化 Agent | `global, project` | `local-private` (`reference_only`) | `proposal_only` / `import_as_source` | `false` | `exports/{hermes,openclaw}/` + 微信 ClawBot 插件 |

---

## 安全与治理模型（已对账审计）

### 1. 写入治理与受控自动审批（Constrained Auto-Approve 四重物理门禁）

在 MCP 接口层，Agent **无法**批准提案或直接修改 `wiki/`——**服务端根本不存在 `approve` MCP 工具**。Agent 提炼出的所有候选经验都必须通过 `memory.propose_write` 写入 `inbox/proposals/`（状态为 `proposed`，自动排除在活跃 `context_pack` 召回之外）。

候选记忆晋升进 `wiki/` **只能**通过本地 CLI（`bin/agent-memory-cli proposals approve <id>`），支持两种明确模式，且始终保留人类物理确认边界：

1. **纯人工 CLI 审批（默认）：** 由你本人在终端执行 `agent-memory-cli proposals approve <id>`（记录 `approved_by: user`）。
2. **受控自动审批（Constrained Auto-Approve，面向日常编码 Agent 的可选便捷模式）：** 仅当**以下四项条件同时满足**时，Agent 才可调用 `agent-memory-cli proposals approve <id> --by <agent>:auto`：
   - **同会话自提 ID：** 该提案由当前 Agent 在本次会话内刚通过 `propose_write` 创建（绝不允许批准历史积压、跨会话或后台 Dreaming 产生的 ID）。
   - **明确批准词：** 你针对该具体候选给出了明确批准指令（如“批准 / 确认 / 写入 / 归档 / approve”；“不错”、“先放着”等模糊表达一律不算）。
   - **执行前审计复述：** Agent 在运行命令前先打印 `title + id`，并在落盘 Markdown frontmatter 中写入 `approved_by: <agent>:auto`，确保 Git 审计历史中“人工直批”与“Agent 代跑”清晰可辨。
   - **保留终端物理闸门：** 客户端的命令执行确认弹窗（Claude Code Bash 确认 / Codex、Gemini CLI、Antigravity 或 WorkBuddy 的逐次命令审批）**必须保持开启，严禁加入免确认白名单（allowlist）**——那一次人工点击正是防御提示词注入与误判的物理闸门。

任一条件不满足时，严格退回纯人工 CLI 审批。详见 [`AGENTS.md`](AGENTS.md) 与 [`docs/security-hardening.md`](docs/security-hardening.md)。

### 2. 为什么存在 `secrets/` 目录 —— 仅存引用指针，零明文值

仓库内的 `secrets/` 目录**只存放不含任何秘密值的引用元数据**：

- [`secrets/refs.yaml`](secrets/refs.yaml) —— 将逻辑密钥 ID（如 `telegram_bot_token`、`dreaming_api_key`）映射到外部凭据后端指针（`provider`、`service`、`account`、轮换周期、`migration_policy`），**零明文密钥值**。
- [`secrets/devices.yaml`](secrets/devices.yaml) —— 公开设备元数据模板。

该承诺由自动化测试与门禁双重强制：
- `scripts/secret_scan.py` 在 CI、`pre-commit` 钩子以及 `bin/agent-memory-mcp` 索引/提案入口三处同时扫描（`sensitivity: secret` 标签仅用于阻止正文进入 SQLite/FTS 索引，绝不允许真实密钥值写入仓库）。
- `scripts/phase1_5_secrets_check.rb` 持续校验 `refs.yaml` 不含任何疑似密钥，且强制拦截并忽略 `.age` 加密迁移包。

#### 跨平台 `SecretBackend`（`scripts/secret_backend.py`）

不再局限于 macOS。所有凭据读取均走 Fail-Closed 的 `SecretBackend` 抽象层（缺失或锁定时立即报错拒绝，绝不静默回退读取普通环境变量）：

| 后端（Provider） | 支持平台 | 底层工具 / 机制 | 说明 |
|---|---|---|---|
| `macos-keychain` | macOS | `security(1)` 通用密码项 | macOS 下 `provider: auto` 的默认后端 |
| `linux-libsecret` | Linux | `secret-tool(1)`（GNOME Keyring / KWallet） | Linux 下 `provider: auto` 的默认后端 |
| `1password-cli` | macOS / Linux / Windows | `op read`（`op://vault/service/account`） | 适合多设备同步；支持 `op_ref` / `op_vault` |
| `isolated-env` | Linux / Windows / CI | 命名空间变量 `AGENT_MEMORY_SECRET_*` | 仅限显式启用（须同时设置 `AGENT_MEMORY_ALLOW_ENV_SECRETS=1`） |

无需修改 `refs.yaml`，即可按机器或 CI 环境切换当前激活后端：

```bash
export AGENT_MEMORY_SECRET_BACKEND="linux-libsecret"  # 可选: 1password-cli / isolated-env / macos-keychain
bin/agent-memory-cli secrets check
```

详见 [`docs/secret-manager-recipes.md`](docs/secret-manager-recipes.md)。

### 3. 一图看懂 Dreaming —— 受控离线记忆整理

**Dreaming** 是一套离线、只读的记忆复盘与整理流程：将显式导入的会话证据与项目既有记忆对照，生成可供人工审阅的 `create`（新建）、`supersede`（替代）、`merge`（合并）或 `retract`（撤回）草案——**绝不自动改写 `wiki/`**。

![Dreaming 治理流程图](docs/assets/dreaming.zh-CN.svg)

- **本机会话证据：** 可通过 `episodes import` 导入选定会话，或按需运行 `episodes harvest` 增量采集多宿主会话。采集原文留在本机，Dreaming 生成待审草案。
- **严格的远程出站边界：** 远程分析（`memory.dream_next` / `read` / `refine` / `submit`）要求对应 Agent 策略显式开启 `cloud_processing: true`，且仅释放 `public` / `project-public` 级材料（单次快照上限 ≤ 96 KB）。可选 API 或本机回环（loopback）模型后端通过 [`policies/inference.yaml`](policies/inference.yaml) 配置。
- **原子更新与崩溃回滚：** 审批纠错在 `vault_lock` 文件锁下执行，更新前核验目标文件哈希，并通过事务回滚日志（`inbox/transactions/`）保障异常中断可恢复且不覆盖人工改动。

详见 [`docs/local-memory-upgrade.md`](docs/local-memory-upgrade.md)。

用 Obsidian Desktop 打开仓库，运行 `bin/agent-memory-cli obsidian sync --configure-vault` 安装 Console 2.0。重新加载 Obsidian 后，在 **设置 → 第三方插件 → 启用第三方插件** 中确认 **Agent Memory Hub** 已启用。治理台支持召回调试、冲突裁决、当前笔记检查和血缘时间线。[Obsidian 集成指南](docs/obsidian-integration.md)

---

## 全部 29 个 MCP 工具

`bin/agent-memory-mcp serve` 通过 stdio 提供 29 个标准工具（默认使用换行分隔 JSON，自动识别并兼容 LSP `Content-Length` 分帧）：

| 类别 | MCP 工具 | 治理规则与行为说明 |
|---|---|---|
| **记忆召回（只读）** | `memory.context_pack`, `memory.search`, `memory.get`, `memory.answer` | 按 Agent、范围、敏感度与可见性过滤；`context_pack` 仅召回 `active` 记忆，内置 9 套任务预算模板并附带过期提示 |
| **主题导航与证据** | `memory.navigation`, `memory.episodes_status`, `memory.episodes_search`, `memory.episodes_get` | 按 `repo_agents_md` 策略派生主题目录；按显式项目检索已导入会话事件（原始对话仅作不可信证据，绝不当指令执行） |
| **受控写入提案** | `memory.propose_write` | 仅向 `inbox/proposals/` 写入 `status: proposed` 候选；自动拦截疑似密钥并拒绝 `write_mode: none` 客户端 |
| **召回反馈** | `memory.feedback` | 记录反馈及其验证依据 |
| **Zone W 任务协作板** | `memory.task_post`, `memory.task_read` | 按任务 ID 共享临时交接记录，读取受权限策略约束 |
| **交付回执** | `memory.handoff_read`, `memory.handoff_ack` | 短期授权绑定接收方，回执校验实际交付和证据的哈希 |
| **限权委托** | `memory.delegate_pack` | 为获授权的读取签发绑定任务且可过期的委托令牌 |
| **Zone B 资料采集** | `memory.capture_link`, `memory.capture_text`, `memory.process_captures` | 默认防私网 SSRF 抓取网页/公众号文章转存 Markdown 至 `sources/`，并在 `inbox/needs-review/` 生成待审节点，永不自动升格 |
| **Dreaming（仅草案）** | `memory.dream_next`, `memory.dream_read`, `memory.dream_refine`, `memory.dream_submit` | 分页读取只读快照、支持 1 次受限查询词扩展补搜，经结构与哈希校验后将待审草案保存至 `reports/dreams/` |
| **DEN 深层证据网络** | `memory.den_ingest`, `memory.den_compile`, `memory.den_compile_commit`, `memory.den_query`, `memory.den_compare`, `memory.den_relations`, `memory.den_export` | 带锚点与 `quote_hash` 标脏的长文分段、NumPy BLAS 矩阵混合召回 + 可选离线 Reranker/NLI、限深逐跳验权图深查及 `MD / HTML / PPTX` 导出 |

### Zone W 任务协作板

Agent 通过 `memory.task_post(agent, task_id, note)` 写下交接进度，再用 `memory.task_read(agent, task_id)` 读取。同一个 `task_id` 也可传给 `memory.context_pack`，在预算允许时附上当前 Agent 可见的记录。读取按 Agent 的范围和敏感度策略过滤。记录默认保留 24 小时，最长 72 小时，访问时自动清理过期条目。协作板文件仅保存在本地，独立于记忆索引。

用 `bin/agent-memory-cli workboard list` 查看活跃任务，`workboard show <task_id> --agent codex` 查看记录，`workboard prune` 清理所有任务的过期条目。`workboard promote <task_id>` 将有效记录移入待审提案，支持重复传入 `--entry <id>` 选择条目，也可用 `--project <project>` 指定提案项目。四个命令均支持 `--json`。正式记忆仍须通过 `proposals approve` 人工明确批准。

操作者通过 `workboard handoff-publish` 将任务记录、已批准的决策和原始会话证据交给指定接收方，用 `workboard handoff-status` 查看交付与回执时间。接收方持短期授权调用 `memory.handoff_read`，再将返回的 SHA-256 `delivery_version` 和完整 `evidence_hashes` 传给 `memory.handoff_ack`。Hub 要求先成功读取，源内容改变或哈希不符时拒绝确认。`workboard handoff-read` 和 `workboard handoff-ack` 可从标准输入接收同样的 JSON 请求。详见[交接流程](docs/usage.md#publish-and-acknowledge-a-task-handoff)。

---

## 可复现基准评测与安全验证

所有召回基准与安全检查均在本机隔离临时目录运行，不读取任何个人数据：

| 基准 / 测试套件 | 基线表现 | 当前表现 | 安全与隔离结果 | 复跑命令 |
|---|---|---|---|---|
| **60 组合成复盘召回测试**（`@10`，含 12 条干扰项） | `2/40`（5.0%，旧版 FTS） | **`27/40`**（67.5% 纯文本）/ **`36/40`**（90.0% 结构化范围） | `8/8` 不同版本免误报 · `0/6` 跨项目泄漏 · `0/6` 互补内容误报 | `python3 scripts/evaluate_memory_review.py` |
| **24 组 SHA-256 留出集召回**（`@10`，+6 组近邻对照） | `11/24`（45.8% 纯词法） | **`22/24`**（91.7%，开启 1 次 `dream_refine`） | `0` 跨项目泄漏 · `0` 受限正文泄漏 | `python3 scripts/evaluate_memory_review_holdout.py` |
| **4 项公开 RAG 与冲突基准**（`MultiHop-RAG`、`NoLiMa-32K`、`RAMDocs`、`FRAMES`，每集 `n=32`） | `18.8%` MultiHop · `21.9%` NoLiMa · `0%` RAMDocs 冲突 · `59.4%` FRAMES | **`71.9%`** MultiHop（`178 ms`）· **`68.8%`** NoLiMa（`@1 37.5%`）· **`57.5%`** RAMDocs 冲突精确率（`9.7%` 误导占比）· **`96.9%`** FRAMES（`99.2%` 召回，`123 ms`） | 全程隔离临时库 · 零外部 LLM API · 严格权限与同名消歧门禁 | `python3 scripts/evaluate_lumimax_benchmarks.py --den-only --limit 32 --seed 42` |
| **端到端与安全回归矩阵** | — | **7 套 Ruby 阶段检查 + 436+ 项 Python 测试 + Node 测试** | 双重密钥拦截、SSRF 防护、Fail-Closed 策略、崩溃事务回滚 | `python3 scripts/validate_upgrade.py --portable` |

完整验收与架构报告见 [`docs/memory-review-acceptance.md`](docs/memory-review-acceptance.md)、[`docs/memory-review-followup-acceptance.md`](docs/memory-review-followup-acceptance.md)、[`docs/den-architecture-and-retrieval.md`](docs/den-architecture-and-retrieval.md) 与 [`docs/den-benchmark-exploration-report.md`](docs/den-benchmark-exploration-report.md)。

[20 场景 A/B 基准报告](docs/live-benchmark-report.md)覆盖避坑规则召回、跨 Agent 访问权限、Zone B 隔离和旧版记忆过滤。

[公开数据集基准](docs/public-dataset-benchmark.md)覆盖 `LongMemEval-Cleaned Oracle`、`LoCoMo`、`MultiHop-RAG`、`NoLiMa-32K`、`RAMDocs` 与 `FRAMES` 六项公开评测集。

---

## 快速开始

```bash
# 1. 先预览，再刷新索引、安装 Git 钩子并配置客户端
bin/agent-memory-cli init
bin/agent-memory-cli init --yes

# 2. 用 Python 检查记忆库和客户端配置
bin/agent-memory-cli doctor

# 3. 按任务构建上下文包（支持 codex, claude_code, antigravity, gemini_cli, workbuddy）
bin/agent-memory-mcp context-pack --task "debug fixture timeout" \
  --cwd "/work/example-project" --agent antigravity

# 4. Agent 提议长期经验 → 人工审阅与批准晋升
bin/agent-memory-mcp propose-write --title "Use loopback hostname in HTTP fixtures" \
  --type pitfall --body "Avoid reverse DNS lookups in local test servers." \
  --project example-project --agent gemini_cli
bin/agent-memory-cli proposals list
bin/agent-memory-cli proposals approve <proposal_id>
```

`init` 会检测 Codex、Claude Code、Gemini CLI、Antigravity、WorkBuddy 和 WorkBuddy AI。未检测到客户端时，默认选择全部五种配置。可用 `--agents codex,claude` 指定客户端。已有客户端文件发生变更时只备份一次。检测到 Obsidian 应用或库配置时会自动配置，可通过 `--with-obsidian` 或 `--no-obsidian` 手动指定。CI 中可用 `doctor --portable --json` 跳过本机客户端和 Git 钩子检查。

### WorkBuddy 与 WorkBuddy AI

安装会识别 `~/.workbuddy` 和 `~/.workbuddy-ai`，也可通过 `WORKBUDDY_CONFIG_DIR` 指定目录。同步会安装受管规则、工作流技能、通过 `AGENT_MEMORY_BOUND_AGENT=workbuddy` 绑定身份的 stdio MCP，以及 `UserPromptSubmit` 自动召回钩子。钩子在跳过或失败时保持静默，输出零字节。

```bash
bin/agent-memory-cli startup workbuddy-sync --backup
bin/agent-memory-cli startup workbuddy-check
bin/agent-memory-cli episodes normalize --file /path/to/session.jsonl
bin/agent-memory-cli episodes import --file /path/to/session.jsonl --format workbuddy --project example-project
```

`episodes import --format auto` 也能识别 WorkBuddy 原始日志。详见 [WorkBuddy 配置与导入指南](docs/usage.md#workbuddy-and-workbuddy-ai)。

### 从聊天采集资料

通过 Telegram、飞书长连接或 OpenClaw 接入的个人微信 ClawBot，把链接收进本地待审队列。ClawBot 也能保存知识型长文本，并在本地提取摘要。详见[接入指南](docs/phone-gateway.md)和[实现说明](docs/im-gateway-implementation.md)。

### 入门护栏记忆包

`multi-agent-guardrails` 涵盖安全委派、工具操作和结果复核。`cross-platform-coding-pitfalls` 涵盖桌面应用、数据库和运行时的常见陷阱。每个包包含六条记忆。安装会将 `packs/` 中的模板复制到 `wiki/packs/<id>/` 并刷新召回索引，Obsidian 治理台会为这些记忆显示 `pack:<id>` 徽标。

```bash
bin/agent-memory-cli packs list --json
bin/agent-memory-cli packs install multi-agent-guardrails
bin/agent-memory-cli packs install all
bin/agent-memory-cli packs remove multi-agent-guardrails
bin/agent-memory-cli init --yes --with-packs all
```

可用 `init --with-packs` 加逗号分隔的包 ID 选择安装项。重复安装会保留内容一致的文件。替换已修改的笔记，或卸载包含修改或额外文件的包时，需要显式传入 `--force`。

---

## 仓库目录结构

```text
AGENTS.md / CLAUDE.md / GEMINI.md   面向各端 Agent 的仓库操作契约
bin/                                agent-memory-mcp · agent-memory-cli · agent-memory-message-gateway
policies/                           Fail-Closed 策略引擎（权限、敏感度、导出规则、任务预算、过期阈值、推理边界）
agents/registry.md                  描述性 Agent 名录
profile/ · projects/ · wiki/        Zone A —— 高权威正式记忆（公开仓内为可编辑模板）
captures/ · sources/ · reports/     Zone B —— 原始采集队列、会话证据与 Dreaming 待审草案
reports/workboard/                  Zone W —— 有期限的任务记录、交付与回执
inbox/                              proposals/ · needs-review/ · rejected/ · transactions/（审批门禁与事务日志）
exports/                            codex/ · claude/ · antigravity/ · gemini/ · workbuddy/ · hermes/ · openclaw/（派生构建物）
gateway/                            Telegram、飞书长连接与个人微信 ClawBot（OpenClaw 插件）路由及限流配置
secrets/                            refs.yaml 与 devices.yaml（仅存外部凭据指针 —— 零明文密钥）
scripts/ · tests/ · evals/          7 套阶段安全检查、276 项 Python 测试、公开隐私边界与复盘基准
docs/                               命令参考、安全加固、密钥后端配方、手机网关与升级验收文档
```

---

## 验证与自检

```bash
python3 scripts/validate_upgrade.py --portable   # 运行全部 7 套阶段检查 + Python 回归 + 密钥扫描
python3 scripts/check_public_release.py          # 检查公开分发隐私边界
node --test tests/test_openclaw_wechat.mjs tests/test_obsidian_plugin.cjs       # 微信采集和 Obsidian 插件测试
# 若系统默认 locale 为 ASCII，可在命令前加 LANG=en_US.UTF-8 LC_ALL=en_US.UTF-8
```

## 开源与商业许可

Agent Memory Hub 采用 [AGPL-3.0-only](LICENSE) 开源许可，可另行申请[商业许可](LICENSE-COMMERCIAL.md)。贡献代码时适用[贡献者许可协议（CLA）](CONTRIBUTING.md#contributor-license-agreement-cla)。
