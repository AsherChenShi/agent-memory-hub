import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import secret_backend as sb


class SecretBackendTests(unittest.TestCase):
    def test_resolve_provider_auto_and_override(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENT_MEMORY_SECRET_BACKEND", None)
            self.assertEqual(sb.resolve_provider({"provider": "auto"}, platform="darwin"), "macos-keychain")
            self.assertEqual(sb.resolve_provider({"provider": "auto"}, platform="linux"), "linux-libsecret")
            with self.assertRaises(sb.SecretBackendError) as ctx:
                sb.resolve_provider({"provider": "auto"}, platform="win32")
            self.assertEqual(ctx.exception.code, "SECRET_BACKEND_UNSUPPORTED")

        with mock.patch.dict(os.environ, {"AGENT_MEMORY_SECRET_BACKEND": "1password-cli"}):
            self.assertEqual(sb.resolve_provider({"provider": "macos-keychain"}), "1password-cli")

        with mock.patch.dict(os.environ, {"AGENT_MEMORY_SECRET_BACKEND": "bogus"}):
            with self.assertRaises(sb.SecretBackendError) as ctx:
                sb.resolve_provider({"provider": "macos-keychain"})
            self.assertEqual(ctx.exception.code, "SECRET_BACKEND_UNSUPPORTED")

    def test_linux_libsecret_get_missing_locked_and_store(self):
        backend = sb.LinuxLibsecretBackend()
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(sb.SecretBackendError) as ctx:
                backend.get("agent-memory.telegram", "bot-token")
            self.assertEqual(ctx.exception.code, "SECRET_BACKEND_UNAVAILABLE")

        tool_bin = "/usr/bin/" + "secret-tool"
        with mock.patch("shutil.which", return_value=tool_bin):
            ok = subprocess.CompletedProcess([], 0, stdout="sample-val\n", stderr="")
            with mock.patch("subprocess.run", return_value=ok) as run:
                self.assertEqual(backend.get("agent-memory.telegram", "bot-token"), "sample-val")
                self.assertEqual(
                    run.call_args[0][0],
                    [tool_bin, "lookup", "service", "agent-memory.telegram", "account", "bot-token"],
                )

            missing = subprocess.CompletedProcess([], 1, stdout="", stderr="")
            with mock.patch("subprocess.run", return_value=missing):
                self.assertFalse(backend.present("agent-memory.telegram", "bot-token"))

            locked = subprocess.CompletedProcess([], 1, stdout="", stderr="Collection is locked")
            with mock.patch("subprocess.run", return_value=locked):
                with self.assertRaises(sb.SecretBackendError) as ctx:
                    backend.present("agent-memory.telegram", "bot-token")
                self.assertEqual(ctx.exception.code, "SECRET_BACKEND_LOCKED")

            stored = subprocess.CompletedProcess([], 0, stdout="", stderr="")
            with mock.patch("getpass.getpass", return_value="new-val"), \
                 mock.patch("subprocess.run", return_value=stored) as run:
                backend.set_interactive("agent-memory.telegram", "bot-token")
                self.assertEqual(run.call_args.kwargs["input"], "new-val")
                self.assertNotIn("new-val", run.call_args[0][0])

    def test_onepassword_cli_read_and_error_classification(self):
        backend = sb.OnePasswordBackend()
        with mock.patch("shutil.which", return_value=None):
            with self.assertRaises(sb.SecretBackendError) as ctx:
                backend.get("agent-memory.telegram", "bot-token")
            self.assertEqual(ctx.exception.code, "SECRET_BACKEND_UNAVAILABLE")

        with mock.patch("shutil.which", return_value="/usr/local/bin/op"):
            ok = subprocess.CompletedProcess([], 0, stdout="op-secret\n", stderr="")
            with mock.patch("subprocess.run", return_value=ok) as run:
                val = backend.get(
                    "agent-memory.telegram",
                    "bot-token",
                    {"op_ref": "op://Vault/Telegram/bot-token"},
                )
                self.assertEqual(val, "op-secret")
                self.assertEqual(
                    run.call_args[0][0],
                    ["/usr/local/bin/op", "read", "--no-newline", "op://Vault/Telegram/bot-token"],
                )

            locked = subprocess.CompletedProcess([], 1, stdout="", stderr="[ERROR] You are not signed in")
            with mock.patch("subprocess.run", return_value=locked):
                with self.assertRaises(sb.SecretBackendError) as ctx:
                    backend.get("agent-memory.telegram", "bot-token")
                self.assertEqual(ctx.exception.code, "SECRET_BACKEND_LOCKED")

            missing = subprocess.CompletedProcess([], 1, stdout="", stderr="[ERROR] item not found")
            with mock.patch("subprocess.run", return_value=missing):
                self.assertFalse(backend.present("agent-memory.telegram", "bot-token"))

    def test_isolated_env_requires_explicit_opt_in_and_namespaced_var(self):
        backend = sb.IsolatedEnvBackend()
        var = "AGENT_MEMORY_SECRET_AGENT_MEMORY_TELEGRAM_BOT_TOKEN"
        with mock.patch.dict(os.environ, {var: "val-123"}, clear=True):
            with self.assertRaises(sb.SecretBackendError) as ctx:
                backend.get("agent-memory.telegram", "bot-token")
            self.assertEqual(ctx.exception.code, "SECRET_BACKEND_LOCKED")

        with mock.patch.dict(
            os.environ,
            {"AGENT_MEMORY_ALLOW_ENV_SECRETS": "1", var: "val-123"},
            clear=True,
        ):
            self.assertEqual(backend.get("agent-memory.telegram", "bot-token"), "val-123")
            self.assertTrue(backend.present("agent-memory.telegram", "bot-token"))

        with mock.patch.dict(os.environ, {"AGENT_MEMORY_ALLOW_ENV_SECRETS": "1"}, clear=True):
            self.assertFalse(backend.present("agent-memory.telegram", "bot-token"))

    def test_macos_backend_missing_never_falls_back_to_env(self):
        with mock.patch.dict(
            os.environ,
            {
                "AGENT_MEMORY_ALLOW_ENV_SECRETS": "1",
                "AGENT_MEMORY_SECRET_AGENT_MEMORY_TELEGRAM_BOT_TOKEN": "should-not-read",
            },
            clear=False,
        ), mock.patch.object(sb, "resolve", return_value=("agent-memory.telegram", "bot-token", {"provider": "macos-keychain"})), \
           mock.patch.object(sb, "keychain_get", side_effect=sb.SecretBackendError("SECRET_BACKEND_MISSING", "absent")):
            os.environ.pop("AGENT_MEMORY_SECRET_BACKEND", None)
            with self.assertRaises(sb.SecretBackendError) as ctx:
                sb.get_secret("telegram_bot_token")
            self.assertEqual(ctx.exception.code, "SECRET_BACKEND_MISSING")


if __name__ == "__main__":
    unittest.main()
