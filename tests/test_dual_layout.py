import unittest

from tests.test_release_acceptance import entry, plan_for


class DualLayoutTests(unittest.TestCase):
    def test_legacy_and_v8_documents_produce_the_same_account_plan(self):
        legacy = {
            "codex-api-key": [
                entry("fixture-1", "one.invalid", 20),
                entry("fixture-2", "two.invalid", 8),
            ]
        }
        v8 = {
            "config-version": 8,
            "api-keys": {
                "codex": [
                    {
                        "name": "fixture-group",
                        "base-url": "https://one.invalid",
                        "priority": 20,
                        "models": [{"name": "gpt-fixture", "alias": ""}],
                        "keys": [{"api-key": "fixture-1", "priority": 20,
                                  "models": [{"name": "gpt-fixture", "alias": ""}]}],
                    },
                    {
                        "name": "second-group",
                        "base-url": "https://two.invalid",
                        "priority": 8,
                        "models": [{"name": "gpt-fixture", "alias": ""}],
                        "keys": [{"api-key": "fixture-2", "priority": 8,
                                  "models": [{"name": "gpt-fixture", "alias": ""}]}],
                    },
                ]
            },
        }
        legacy_plan, _ = plan_for(legacy, "native")
        v8_plan, _ = plan_for(v8, "native")
        self.assertEqual(
            [(row["section"], row["account"]["credentials"]["api_key"],
              row["account"].get("priority"))
             for row in legacy_plan],
            [(row["section"], row["account"]["credentials"]["api_key"],
              row["account"].get("priority"))
             for row in v8_plan],
        )


if __name__ == "__main__":
    unittest.main()
