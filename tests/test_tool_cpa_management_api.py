import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import tool


class CPAManagementConfigTests(unittest.TestCase):
    def test_remote_read_uses_versioned_raw_config_endpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            missing_config = str(Path(folder) / "missing.yaml")
            settings = {
                "config_path": missing_config,
                "cpa_management_key": "fixture-key",
                "cpa_base_url": "https://cpa.example/base/",
            }
            with patch.object(tool, "project_path", return_value=missing_config), patch.object(
                    tool, "_http", return_value=(200, "source: raw\n")) as request:
                raw, source = tool.fetch_cpa_text(settings)

        self.assertEqual(raw, "source: raw\n")
        self.assertEqual(source, "https://cpa.example/base")
        request.assert_called_once()
        args, kwargs = request.call_args
        self.assertEqual(args[0], "GET")
        self.assertEqual(args[1], "https://cpa.example/base/v8/management/config.yaml?raw=true")
        self.assertEqual(args[2]["Authorization"], "Bearer fixture-key")
        self.assertEqual(args[2]["X-Management-Key"], "fixture-key")
        self.assertEqual(kwargs["timeout"], 30)


if __name__ == "__main__":
    unittest.main()
