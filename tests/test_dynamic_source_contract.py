import unittest

from dynamic_source_contract import CPA_GROUP_EXPANSION_RE, derive_model_catalog


class DynamicSourceContractTests(unittest.TestCase):
    def test_accepts_old_and_exported_group_expansion_helpers(self):
        old = "func expandV8Groups(groups *yaml.Node, provider string) (*yaml.Node, error) {"
        new = "func ExpandV8Groups(groups *yaml.Node, provider string) (*yaml.Node, error) {"
        self.assertIsNotNone(CPA_GROUP_EXPANSION_RE.search(old))
        self.assertIsNotNone(CPA_GROUP_EXPANSION_RE.search(new))

    def test_channel_getter_bound_to_catalog_field_is_supported(self):
        definitions = "\n".join([
            "package registry",
            "type ModelInfo struct { ID string `json:\"id\"` }",
            "type staticModelsJSON struct { GoogleUltra []*ModelInfo `json:\"google-ultra\"` }",
            "func GetGoogleUltraModels() []*ModelInfo { return cloneModelInfos(getModels().GoogleUltra) }",
            "func GetStaticModelDefinitionsByChannel(channel string) []*ModelInfo { return cloneModelInfos(staticModelDefinitionsByChannel(strings.ToLower(strings.TrimSpace(channel)))) }",
            "func staticModelDefinitionsByChannel(channel string) []*ModelInfo {",
            "    data := getModels()",
            "    if data == nil { data = &staticModelsJSON{} }",
            "    switch channel {",
            "    case \"google-ultra\": return GetGoogleUltraModels()",
            "    default: return nil",
            "    }",
            "}",
        ])
        texts = {
            "internal/registry/model_definitions.go": definitions,
            "internal/registry/model_updater.go": "package registry\n//go:embed models/models.json\nvar modelData []byte\n",
            "internal/registry/models/models.json": '{"google-ultra":[{"id":"gemini-ultra-test"}]}',
        }

        catalogue, evidence = derive_model_catalog(texts, {"GoogleUltra": "google-ultra"})

        self.assertEqual(catalogue, {"GoogleUltra": [{"name": "gemini-ultra-test"}]})
        self.assertEqual(evidence["channels"]["google-ultra"], "google-ultra")


if __name__ == "__main__":
    unittest.main()
