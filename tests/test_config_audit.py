import unittest

import config_audit


class ConfigAuditTests(unittest.TestCase):
    def test_weight_zero_and_disabled_are_visible(self):
        document = {
            "routing": {"strategy": "weighted-round-robin"},
            "codex-api-key": [
                {"api-key": "sk-hidden-a", "base-url": "https://a.example/v1",
                 "weight": 0, "models": [{"name": "gpt-a"}]},
                {"api-key": "sk-hidden-b", "base-url": "https://b.example/v1",
                 "weight": 1, "models": [{"name": "gpt-b"}]},
            ],
            "openai-compatibility": [
                {"name": "disabled-provider", "base-url": "https://c.example/v1",
                 "disabled": True, "models": [{"name": "gpt-c"}],
                 "api-key-entries": [{"api-key": "sk-hidden-c", "weight": 1}]},
                {"name": "zero-key", "base-url": "https://d.example/v1",
                 "models": [{"name": "gpt-d"}],
                 "api-key-entries": [{"api-key": "sk-hidden-d", "weight": 0}]},
            ],
        }
        result = config_audit.audit_document(document)
        self.assertEqual(result["summary"]["total"], 4)
        self.assertEqual(result["summary"]["inactive"], 3)
        self.assertNotIn("sk-", str(result))
        reasons = result["summary"]["reasons"]
        self.assertEqual(reasons["weight<=0"], 2)
        self.assertEqual(reasons["disabled"], 1)

    def test_v8_groups_are_audited(self):
        document = {
            "config-version": 8,
            "routing": {"strategy": "weighted-round-robin"},
            "api-keys": {
                "codex": [
                    {"name": "off", "base-url": "https://off.example/v1",
                     "keys": [{"api-key": "sk-off", "weight": 0,
                               "models": [{"name": "gpt-x"}]}]},
                    {"name": "on", "base-url": "https://on.example/v1",
                     "keys": [{"api-key": "sk-on", "weight": 1,
                               "models": [{"name": "gpt-y"}]}]},
                ]
            },
        }
        result = config_audit.audit_document(document)
        self.assertEqual(result["summary"]["inactive"], 1)
        self.assertEqual(result["inactive"][0]["section"], "api-keys.codex")
        self.assertNotIn("sk-", str(result))

    def test_empty_models_are_reported(self):
        document = {
            "routing": {"strategy": "round-robin"},
            "claude-api-key": [
                {"api-key": "sk-empty", "base-url": "https://e.example/v1",
                 "weight": 1, "models": []},
            ],
        }
        result = config_audit.audit_document(document)
        self.assertEqual(result["summary"]["inactive"], 1)
        self.assertIn("models=empty", result["inactive"][0]["reasons"])

    def test_group_parent_is_not_counted_as_an_extra_api_key(self):
        document = {
            "routing": {"strategy": "weighted-round-robin"},
            "openai-compatibility": [{
                "base-url": "https://provider.example/v1",
                "models": [{"name": "gpt-fixture"}],
                "api-key-entries": [
                    {"api-key": "fixture-key-a", "weight": 1},
                    {"api-key": "fixture-key-b", "weight": 0},
                ],
            }],
        }
        result = config_audit.audit_document(document)
        self.assertEqual(result["summary"]["total"], 2)
        self.assertEqual(result["summary"]["active"], 1)
        self.assertEqual(result["summary"]["inactive"], 1)
        self.assertTrue(all("name" not in row for row in result["inactive"]))

    def test_duplicate_yaml_fields_are_rejected_without_echoing_values(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.yaml"
            path.write_text(
                "codex-api-key:\n  - api-key: fixture-secret-value\n    api-key: duplicate-secret-value\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "duplicate or invalid YAML mapping keys") as raised:
                config_audit.audit_file(str(path))
            self.assertNotIn("fixture-secret-value", str(raised.exception))
            self.assertNotIn("duplicate-secret-value", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
