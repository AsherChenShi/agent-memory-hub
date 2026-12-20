#!/bin/bash
set -euo pipefail
umask 077

repo=https://github.com/AsherChenShi/agent-memory-hub
version=v1.2.0
export AGENT_MEMORY_HOME=${AGENT_MEMORY_HOME:-"$HOME/.agent-memory-hub"}
if [[ $AGENT_MEMORY_HOME != /* ]]; then
  AGENT_MEMORY_HOME="$PWD/$AGENT_MEMORY_HOME"
fi
install_dir=$AGENT_MEMORY_HOME

fail() { printf '\n安装未完成。%s\n' "$*" >&2; exit 1; }

printf '\nAgent Memory Hub · 一键安装\n\n[1/4] 检查 Mac 和 Python 环境…\n'
[[ $(uname -s) == Darwin ]] || fail '请在 macOS 上双击运行此文件。'
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
python=
for candidate in "$(command -v python3 || true)" /opt/homebrew/bin/python3 /usr/local/bin/python3; do
  [[ -x $candidate ]] || continue
  if [[ $candidate == /usr/bin/python3 ]] && ! /usr/bin/xcode-select -p >/dev/null 2>&1; then continue; fi
  if "$candidate" -c 'import sqlite3, sys; assert sys.version_info >= (3, 9); sqlite3.connect(":memory:").execute("CREATE VIRTUAL TABLE smoke USING fts5(content)")' 2>/dev/null; then
    python=$candidate
    break
  fi
done
[[ -n $python ]] || fail '请先从 https://www.python.org/downloads/macos/ 安装 Python 3.9 或更新版本，再双击此文件。'
if [[ $(command -v python3 || true) != "$python" ]]; then
  export PATH="$(dirname -- "$python"):$PATH"
fi

scratch=$(mktemp -d "${TMPDIR:-/tmp}/amh-install.XXXXXXXX")
web_pid=
startup_log=
cleanup() {
  if [[ -n $web_pid ]]; then kill "$web_pid" 2>/dev/null || true; fi
  if [[ -n $startup_log ]]; then rm -f -- "$startup_log"; fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

printf '\n[2/4] 下载并初始化记忆库…\n'
git_path=$(command -v git || true)
if [[ $git_path == /usr/bin/git ]] && ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
  git_path=
fi
if [[ -n $git_path ]] && "$git_path" clone --depth 1 --branch main "$repo.git" "$scratch/source"; then
  source_dir="$scratch/source"
else
  printf '改用 GitHub Release %s 安装包。\n' "$version"
  asset="agent-memory-hub-$version"
  /usr/bin/curl --fail --show-error --silent --location --retry 2 --connect-timeout 10 \
    --proto '=https' --proto-redir '=https' "$repo/releases/download/$version/$asset.tar.gz" \
    -o "$scratch/source.tar.gz" || fail '下载失败。请检查网络能否访问 GitHub 后重试。'
  /usr/bin/tar -xzf "$scratch/source.tar.gz" -C "$scratch" || fail '安装包解压失败，请重试。'
  source_dir="$scratch/$asset"
fi
[[ -f $source_dir/install.sh ]] || fail '下载内容缺少 install.sh。'
/bin/bash "$source_dir/install.sh" || fail '初始化失败，请查看上方终端信息。'
cli="$install_dir/bin/agent-memory-cli"

printf '\n[3/4] 运行安装检查…\n'
"$python" "$cli" doctor --portable || fail '环境检查未通过，请查看上方终端信息。'

printf '\n[4/4] 启动本机控制台…\n'
logs="$install_dir/logs"
mkdir -p -- "$logs"
startup_log=$(mktemp "$logs/installer-launch.XXXXXXXX")
web_log="$logs/installer-web.log"
nohup "$python" "$cli" ui --no-open >"$startup_log" 2>>"$web_log" </dev/null &
web_pid=$!
launch_url=
for ((attempt=0; attempt<100; attempt++)); do
  kill -0 "$web_pid" 2>/dev/null || fail "控制台启动失败。日志在 ${web_log}。"
  launch_url=$(sed -n 's/^Open the local governance console: //p' "$startup_log")
  if [[ $launch_url =~ ^http://127\.0\.0\.1:[0-9]+/launch\?token=[A-Za-z0-9_-]+$ ]]; then
    console_url="${launch_url%%/launch*}/"
    if /usr/bin/curl --fail --silent --noproxy '*' --max-time 1 "$console_url" >/dev/null; then break; fi
  fi
  sleep .2
done
[[ $attempt -lt 100 ]] || fail "控制台未及时就绪。日志在 ${web_log}。"

# The existing one-time link authorizes the browser and redirects to the root URL.
if [[ ${AMH_INSTALL_NO_OPEN:-0} == 1 ]] || ! open "$launch_url"; then
  printf '在浏览器中打开此一次性链接\n%s\n' "$launch_url"
fi
printf '\n安装完成\n  安装路径  %s\n  控制台    %s\n  下次启动  ' "$install_dir" "$console_url"
printf '%q ui\n  接入 Codex、Claude Code、Gemini CLI，运行\n  %q init --yes --no-obsidian --agents codex,claude,gemini\n' "$cli" "$cli"
printf '  控制台进程  %s\n' "$web_pid"
web_pid=
