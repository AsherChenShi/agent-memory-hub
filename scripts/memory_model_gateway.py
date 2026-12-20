"""Opt-in, loopback-only, one-turn Chat Completions adapter for a trusted local model."""
import argparse
import hashlib
import hmac
import http.client
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
from secret_scan import scan_text


def load_engine():
    path = Path(__file__).resolve().parents[1] / "bin/agent-memory-mcp"
    loader = importlib.machinery.SourceFileLoader("amh_engine", str(path))
    engine = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(engine)
    return engine


def bind(engine, *, enabled=False, agent, project, model, token, upstream_port,
         allow_input=False, port=0, timeout=8):
    if not enabled or not allow_input or not token.isascii() or len(token) < 32:
        raise PermissionError("explicit local input permission and a client binding required")
    if not project or not model or not agent or not 0 < upstream_port <= 65535:
        raise ValueError("missing route")
    seen = set()
    binding = hashlib.sha256(token.encode()).digest()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def setup(self):
            self.request.settimeout(timeout)
            super().setup()

        def stop(self, code):
            self.send_response(code)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):
            auth = self.headers.get("Authorization", "")
            key = self.headers.get("X-Request-ID", "")
            if (self.path != "/v1/chat/completions" or "Origin" in self.headers
                    or "Transfer-Encoding" in self.headers or not auth.startswith("Bearer ")
                    or not hmac.compare_digest(binding, hashlib.sha256(auth[7:].encode()).digest())
                    or not re.fullmatch("[a-zA-Z0-9_-]{12,80}", key)):
                return self.stop(403)
            ident = hashlib.sha256(key.encode()).digest()
            if ident in seen or len(seen) >= 10000:
                return self.stop(409)
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 32768 or len(self.headers.get_all("Content-Length")) != 1:
                    return self.stop(413)
                obj = json.loads(self.rfile.read(size))
                msg, = obj["messages"]
                text = msg["content"]
                stream = obj.get("stream", False)
                if (set(obj) - {"model", "messages", "stream"} or obj["model"] != model
                        or type(stream) is not bool or msg != dict(role="user", content=text)
                        or not isinstance(text, str) or not text.strip() or scan_text(text)
                        or "agent-memory-auto-recall" in text or "Agent Memory Context Pack" in text):
                    return self.stop(403)
                if agent not in engine.load_policy()["agents"]:
                    return self.stop(403)
                pack = engine.context_pack(dict(agent=agent, project=project, mode="auto_recall",
                                                task=text, strict_read=True))
                if (pack["rules_incomplete"] or pack["reset_required"] or pack["project"] != project
                        or pack["redacted_count"] or scan_text(pack["content"].replace(pack["nonce"], "").replace(pack["recall_id"], ""))
                        or any(i["access"] != "allow" or i["sensitivity"] not in {"public","project-public"}
                               for i in pack["items"])):
                    return self.stop(403)
                obj["messages"].insert(0, {"role":"user", "content":pack["content"]})
            except (KeyError, ValueError, TypeError, RuntimeError, OSError):
                return self.stop(400)
            seen.add(ident)
            upstream = http.client.HTTPConnection("127.0.0.1", upstream_port, timeout=timeout)
            started = False
            try:
                upstream.request("POST", self.path, json.dumps(obj).encode(), {"Content-Type":"application/json"})
                result = upstream.getresponse()
                if result.status != 200:
                    return self.stop(502)
                if not stream:
                    body = result.read(4194305)
                    if len(body) > 4194304:
                        return self.stop(502)
                    json.loads(body)
                self.send_response(200)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
                self.end_headers()
                started = True
                if stream:
                    while chunk := result.read1(8192):
                        self.wfile.write(chunk)
                        self.wfile.flush()
                else:
                    self.wfile.write(body)
            except (OSError, http.client.HTTPException, ValueError):
                if not started:
                    self.stop(502)
                self.close_connection = True
            finally:
                upstream.close()

    return HTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("project","agent","model"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--upstream-port", type=int, required=True)
    p.add_argument("--enabled", action="store_true")
    p.add_argument("--allow-input", action="store_true")
    with bind(load_engine(), token=os.environ.pop("AMH_LOCAL_BINDING", ""), **vars(p.parse_args())) as server:
        server.serve_forever()
