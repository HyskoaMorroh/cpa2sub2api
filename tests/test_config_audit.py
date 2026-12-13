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
        self.assertEqual(result["summary"]["total"], 6)
        self.assertEqual(result["summary"]["inactive"], 4)
        self.assertNotIn("sk-", str(result))
        reasons = result["summary"]["reasons"]
        self.assertEqual(reasons["weight<=0"], 2)
        self.assertEqual(reasons["disabled"], 2)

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


if __name__ == "__main__":
    unittest.main()
