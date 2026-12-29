import json
import unittest

from dynamic_source_contract import CPA_GROUP_EXPANSION_RE, ContractError, derive_model_catalog, resolve_revision


class DynamicSourceContractTests(unittest.TestCase):
    @staticmethod
    def _commit_response(sha):
        return json.dumps({"sha": sha, "commit": {"committer": {"date": "2026-12-21T00:00:00Z"}}})

    def test_latest_uses_published_release_tag(self):
        urls = []
        def fetch(_method, url, **_kwargs):
            urls.append(url)
            if url.endswith("/releases/latest"):
                return 200, json.dumps({"tag_name": "v1.2.3"})
            self.assertTrue(url.endswith("/commits/v1.2.3"))
            return 200, self._commit_response("a" * 40)

        result = resolve_revision({"repo": "owner/project", "ref": "latest"}, fetch=fetch)
        self.assertEqual(result["ref"], "v1.2.3")
        self.assertEqual(result["commit"], "a" * 40)
        self.assertEqual(len(urls), 2)

    def test_latest_404_without_release_falls_back_to_head(self):
        urls = []
        def fetch(_method, url, **_kwargs):
            urls.append(url)
            if url.endswith("/releases/latest"):
                return 404, "{}"
            self.assertTrue(url.endswith("/commits/HEAD"))
            return 200, self._commit_response("b" * 40)

        result = resolve_revision({"repo": "owner/project", "ref": "latest"}, fetch=fetch)
        self.assertEqual((result["ref"], result["commit"]), ("HEAD", "b" * 40))
        self.assertEqual(len(urls), 2)

    def test_latest_api_errors_and_invalid_metadata_do_not_fall_back_to_head(self):
        cases = (
            (403, "{}"),
            (429, "{}"),
            (500, "{}"),
            (200, "not-json"),
            (200, json.dumps({"tag_name": "bad/tag"})),
        )
        for status, body in cases:
            with self.subTest(status=status, body=body):
                urls = []
                def fetch(_method, url, **_kwargs):
                    urls.append(url)
                    return status, body

                with self.assertRaises(ContractError):
                    resolve_revision({"repo": "owner/project", "ref": "latest"}, fetch=fetch)
                self.assertEqual(len(urls), 1)
                self.assertTrue(urls[0].endswith("/releases/latest"))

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
