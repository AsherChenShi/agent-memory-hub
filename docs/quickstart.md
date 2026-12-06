# Quickstart / 试用指南

## Windows 10 / 11

解压 [Windows 安装包](https://github.com/AsherChenShi/agent-memory-hub/releases/download/v0.3.0/Install-Agent-Memory-Hub-Windows.zip)，双击 `Install-Agent-Memory-Hub.bat`。
安装需要能访问 GitHub。首次运行可按提示通过 winget 安装带 SQLite FTS5 的 Python 3.10+。
完成后浏览器会打开本地治理中心。之后双击
`%USERPROFILE%\.agent-memory-hub\Start-Agent-Memory-Hub-UI.bat` 即可再次进入。
同目录的 `bin` 提供 `agent-memory-cli.cmd` 和 `agent-memory-mcp.cmd`。

有 Git 时安装器从 `main` 克隆，重跑时以 fast-forward 更新该 Git 安装。无 Git 时首次安装使用
Release 源码 ZIP，重跑时刷新本地索引。Windows 的委托令牌需要配置支持的秘密后端。

## macOS、Linux 和 WSL

在 macOS、Linux 或 Windows WSL 中使用 Bash。需要 Python 3.9+（含 SQLite
FTS5）。在线安装还需要 Git。基础安装只使用 Python 标准库。

1. 在线安装，或解压下载的 `.tar.gz` / `.zip` 后在包目录执行 `bash install.sh`。

   ```bash
   curl -fsSL https://raw.githubusercontent.com/AsherChenShi/agent-memory-hub/main/install.sh | bash
   ```

2. 检查本机安装。也可以用 `git clone` 后在检出目录运行 `./install.sh`，随后在该目录执行检查。

   ```bash
   cd "${AGENT_MEMORY_HOME:-$HOME/.agent-memory-hub}"
   export PATH="$PWD/bin:$PATH"
   agent-memory-cli doctor --portable
   ```

3. 启动治理中心，在浏览器打开终端输出的本机链接。按 Ctrl+C 停止。

   ```bash
   agent-memory-cli ui
   ```

默认监听 `127.0.0.1:8765`。端口占用时会打印备用端口。终端链接含一次性登录凭证，应该留在本机。

安装到自定义目录时，先设置 `export AGENT_MEMORY_HOME=/path/to/hub`。重复安装会刷新
原有索引。若路径属于另一个目录，安装程序会提示更换目录。Git 安装可在检出目录用
`git pull --ff-only` 更新代码，再运行 `./install.sh`。离线升级可安装到另一目录，
由你迁移本地数据。

Optional MCP setup / 可选接入（替换客户端名称，支持逗号分隔）。

```bash
agent-memory-cli init --dry-run --no-obsidian --agents codex
agent-memory-cli init --yes --no-obsidian --agents codex,claude,gemini,antigravity
```

默认使用 SQLite FTS5/BM25。需要混合召回时，按 [本地向量配置](usage.md#offline-hybrid-retrieval)
准备本地模型，再从 Hub 目录启动后台构建。

```bash
agent-memory-cli index embeddings >logs/embeddings.log 2>&1 &
agent-memory-cli index status
```
