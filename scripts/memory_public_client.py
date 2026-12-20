"""Tool-free, single-turn native clients for explicitly authorized public probes."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

AGENTS = ("codex", "antigravity")
UNSAFE = re.compile(
    r"(?:/(?:Users|home|private)/|~/|[a-z]:\\|https?://|www\.|[\w.+-]+@[\w.-]+"
    r"|(?:\d[ .-]?){10}|(?:\d{1,3}\.){3}\d{1,3}|\b(?:bearer|password|passwd|authorization|"
    r"access[_-]?token|api[_-]?key|private[_-]?key|cookie|secret|credentials?)\b|"
    r"[a-z0-9_-]{32,}|手机号|身份证|密码|密钥|家庭住址|微信号|邮箱|银行账号|"
    r"[\x00-\x08\x0b-\x1f\u200b-\u200f\u202a-\u202e\ufeff])", re.I)


def response(agent, stream, model):
    frames = [json.loads(line) for line in stream.splitlines() if line.strip()]
    if len(frames) < 2:
        raise ValueError("incomplete client response")
    if agent == "codex":
        kinds = [f["type"] for f in frames]
        if kinds[:2] != ["thread.started", "turn.started"] or kinds[-1] != "turn.completed":
            raise ValueError("unexpected turn")
        messages = []
        for frame in frames[2:-1]:
            item = frame["item"]
            if frame["type"] not in ("item.started", "item.completed") or item["type"] not in (
                    "agent_message", "reasoning"):
                raise ValueError("unexpected client action")
            if item["type"] == "agent_message" and frame["type"] == "item.completed":
                if item.get("phase") != "final_answer":
                    raise ValueError("unexpected message")
                messages.append(item["text"])
        message, = messages
        usage = frames[-1]["usage"]
        if not {"input_tokens", "output_tokens", "cached_input_tokens"} <= usage.keys() or any(
                type(value) is not int or value < 0 for value in usage.values()):
            raise ValueError("invalid usage")
    else:
        info, result = frames[0]["init"], frames[-1]["result"]
        if (agent != "antigravity" or frames[0]["event"] != "init" or frames[-1]["event"] != "result"
                or (model and info["model"] != model) or "agent_memory" in str(info.get("tools", []))
                or result["status"] != "SUCCESS" or result["num_turns"] != 1):
            raise ValueError("unexpected session")
        for frame in frames[1:-1]:
            if frame["event"] != "step_update" or frame["step_update"]["step_type"] not in (
                    "user_input", "agent_response", "thinking"):
                raise ValueError("unexpected client action")
        message, usage = result["response"], result.get("usage", {})
    if not isinstance(message, str):
        raise ValueError("invalid message")
    return message, usage


def invoke_native(agent, prompt, *, model=None):
    executable = shutil.which({"codex": "codex", "antigravity": "agy"}[agent])
    if not executable:
        raise FileNotFoundError("client unavailable")
    keys = {"HOME", "USER", "PATH", "TMPDIR", "LANG", "LC_ALL"}
    choice = ["--model", model] if model else []
    if agent == "codex":
        keys.add("CODEX_HOME")
        command = [executable, "--no-daemon", "exec", "--ephemeral", "--ignore-user-config",
                   "--skip-git-repo-check", "--sandbox", "read-only", *choice,
                   "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
                   "-c", "project_doc_max_bytes=0"]
        for feature in ("shell_tool", "hooks", "memories", "multi_agent", "apps", "plugins"):
            command.extend(["--disable", feature])
        command.extend(["--json", "-"])
    else:
        # Refuse to launch if the host cannot isolate local plugins and memory.
        home = Path.home()
        blocked = [home / name for name in (".codex", "Documents", ".gemini/config", ".gemini/skills",
                   ".gemini/GEMINI.md", ".gemini/antigravity-cli/mcp", ".gemini/antigravity/mcp")]
        blocked.append(Path(__file__).resolve().parents[1])
        profile = "(version 1)(allow default)" + "".join(
            f"(deny file-read* file-write* (subpath {json.dumps(str(path))}))" for path in blocked)
        command = ["/usr/bin/sandbox-exec", "-p", profile, executable, "--sandbox", *choice,
                   "--settings", '{"permissions":{"deny":["*"]}}', "--disable-slash-commands",
                   "--input-format", "stream-json", "--output-format", "stream-json",
                   "--print-timeout", "55s", "--print", ""]
        prompt = json.dumps(dict(event="user", message=dict(role="user", content=prompt))) + "\n"
    with tempfile.TemporaryDirectory() as cwd:
        result = subprocess.run(command, input=prompt, cwd=cwd, check=True, timeout=180,
                                env={k: os.environ[k] for k in keys if k in os.environ},
                                encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    return response(agent, result.stdout, model)
