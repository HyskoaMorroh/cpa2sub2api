import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENTRYPOINT = ROOT / "entrypoint.sh"


def embedded_config_builder() -> str:
    source = ENTRYPOINT.read_text(encoding="utf-8")
    match = re.search(
        r"python - \"\$MIHOMO_DIR/config\.yaml\" \"\$MIHOMO_DIR/priority\.json\" <<'PY'\n(.*?)\nPY\n",
        source,
        re.DOTALL,
    )
    if not match:
        raise AssertionError("embedded Mihomo config builder was not found")
    return match.group(1)


class MihomoEntrypointTests(unittest.TestCase):
    def run_builder(self, folder: str, env: dict[str, str]) -> subprocess.CompletedProcess:
        config = Path(folder) / "config.yaml"
        priority = Path(folder) / "priority.json"
        return subprocess.run(
            [sys.executable, "-c", embedded_config_builder(), str(config), str(priority)],
            env={**os.environ, **env}, text=True, capture_output=True, timeout=5, check=False,
        )

    def test_proxy_config_and_priority_files_are_private(self):
        with tempfile.TemporaryDirectory(prefix="mihomo-private-") as folder:
            result = self.run_builder(folder, {
                "MIHOMO_PROXY_URLS": "socks5://fixture-user:fixture-password@127.0.0.1:11080",
            })
            self.assertEqual(result.returncode, 0, result.stderr)
            config = Path(folder) / "config.yaml"
            priority = Path(folder) / "priority.json"
            self.assertIn("fixture-password", config.read_text(encoding="utf-8"))
            self.assertEqual(json.loads(priority.read_text(encoding="utf-8"))["all"], ["endpoint-1"])
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(priority.stat().st_mode), 0o600)

    def test_invalid_proxy_url_does_not_print_credentials_or_query(self):
        with tempfile.TemporaryDirectory(prefix="mihomo-redact-invalid-") as folder:
            result = self.run_builder(folder, {
                "MIHOMO_PROXY_URLS": "ftp://fixture-user:fixture-password@proxy.invalid/path?token=fixture-token",
            })
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("invalid proxy endpoint 1", output)
            for private_text in ("fixture-user", "fixture-password", "proxy.invalid", "fixture-token"):
                self.assertNotIn(private_text, output)

    def test_unreadable_subscription_error_does_not_echo_url(self):
        with tempfile.TemporaryDirectory(prefix="mihomo-redact-subscription-") as folder:
            result = self.run_builder(folder, {
                "MIHOMO_SUBSCRIPTION_URLS": "http://fixture-user:fixture-password@127.0.0.1:1/sub?token=fixture-token",
            })
            output = result.stdout + result.stderr
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("error_type=URLError", output)
            for private_text in ("fixture-user", "fixture-password", "fixture-token"):
                self.assertNotIn(private_text, output)

    def test_startup_uses_private_directory_and_log_umask(self):
        source = ENTRYPOINT.read_text(encoding="utf-8")
        self.assertIn("umask 077", source)
        self.assertIn('chmod 0700 "$MIHOMO_DIR" "$MIHOMO_DIR/providers"', source)


if __name__ == "__main__":
    unittest.main()
