import unittest

from dynamic_source_contract import CPA_GROUP_EXPANSION_RE


class DynamicSourceContractTests(unittest.TestCase):
    def test_accepts_old_and_exported_group_expansion_helpers(self):
        old = "func expandV8Groups(groups *yaml.Node, provider string) (*yaml.Node, error) {"
        new = "func ExpandV8Groups(groups *yaml.Node, provider string) (*yaml.Node, error) {"
        self.assertIsNotNone(CPA_GROUP_EXPANSION_RE.search(old))
        self.assertIsNotNone(CPA_GROUP_EXPANSION_RE.search(new))


if __name__ == "__main__":
    unittest.main()
