import json
import unittest
from unittest.mock import patch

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
            self.assertTrue(url.endswith("/commits/refs%2Ftags%2Fv1.2.3"))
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

    def test_latest_api_rate_limit_uses_release_page_and_smart_git(self):
        for api_status in (403, 429, "network"):
            with self.subTest(api_status=api_status):
                urls = []
                sha = "c" * 40

                def packet(payload):
                    return f"{len(payload) + 4:04x}".encode("ascii") + payload.encode("utf-8")

                advertisement = (
                    packet("# service=git-upload-pack\n")
                    + b"0000"
                    + packet(sha + " refs/heads/main\0symref=HEAD:refs/heads/main\n")
                    + packet(sha + " refs/tags/v1.2.4\n")
                    + b"0000"
                )

                def fetch(_method, url, **_kwargs):
                    urls.append(url)
                    if url.endswith("/releases/latest") and "/api.github.com/" in url:
                        if api_status == "network":
                            raise OSError("simulated GitHub API network failure")
                        return api_status, "{}"
                    if url.endswith("/releases/latest"):
                        return 200, '<meta property="og:url" content="/owner/project/releases/tag/v1.2.4">'
                    if url.endswith("/commits/refs%2Ftags%2Fv1.2.4"):
                        return 403, "{}"
                    if url.endswith("info/refs?service=git-upload-pack"):
                        return 200, advertisement.decode("utf-8")
                    self.fail("unexpected source URL: " + url)

                result = resolve_revision({"repo": "owner/project", "ref": "latest"}, fetch=fetch)
                self.assertEqual((result["ref"], result["commit"]), ("v1.2.4", sha))
                self.assertEqual(result["revision_transport"], "official_smart_git_get")
                self.assertEqual(len(urls), 4)

    def test_release_never_takes_same_named_branch_or_tag_object(self):
        def packet(payload):
            return f"{len(payload)+4:04x}"+payload
        for tag in (True,False):
            advertised = (packet('# service=git-upload-pack\n')+'0000'
                          +packet('a'*40+' refs/heads/v1.2.4\0symref=HEAD:refs/heads/main\n')
                          +(packet('b'*40+' refs/tags/v1.2.4\n')+packet('c'*40+' refs/tags/v1.2.4^{}\n') if tag else '')+'0000')
            def fetch(_method,url,**kwargs):
                if url.endswith('/releases/latest'):
                    return 200,json.dumps({'tag_name':'v1.2.4'})
                if url.endswith('info/refs?service=git-upload-pack'):
                    return 200,advertised
                return 429,'{}'
            spec={'repo':'owner/project','ref':'latest'}
            if tag:
                self.assertEqual(resolve_revision(spec,fetch=fetch)['commit'],'c'*40)
            else:
                with self.assertRaises(ContractError):
                    resolve_revision(spec,fetch=fetch)

    def test_exact_commits_must_match_and_cannot_be_zero(self):
        for requested,actual in [('a'*40,'b'*40),('0'*40,'0'*40),('HEAD','0'*40)]:
            with self.subTest(requested=requested),self.assertRaises(ContractError):
                resolve_revision({'repo':'owner/project','ref':requested},
                                 fetch=lambda *a,**kw:(200,self._commit_response(actual)))

    def test_limited_api_proves_a_pinned_commit_after_head_advanced(self):
        pin='a'*40
        source={'repo':'owner/project','ref':pin}
        def fetch(_method,url,**kwargs):
            if 'api.github.com' in url:
                return 429,'{}'
            self.fail('must verify the immutable commit, not a moving ref')
        with patch('dynamic_source_contract._public_git_tree',return_value=({'file':{}},'b'*40)) as tree:
            self.assertEqual(resolve_revision(source,fetch=fetch)['commit'],pin)
            self.assertEqual(tree.call_args.args[1]['commit'],pin)
        with patch('dynamic_source_contract._public_git_tree',side_effect=ContractError('commit unavailable')):
            with self.assertRaises(ContractError):
                resolve_revision(source,fetch=fetch)

    def test_latest_rate_limit_rejects_unrelated_release_page(self):
        urls = []

        def fetch(_method, url, **_kwargs):
            urls.append(url)
            if "/api.github.com/" in url:
                return 403, "{}"
            return 200, '<meta property="og:url" content="/another/project/releases/tag/v1.2.4">'

        with self.assertRaises(ContractError):
            resolve_revision({"repo": "owner/project", "ref": "latest"}, fetch=fetch)
        self.assertEqual(len(urls), 2)

    def test_latest_api_errors_and_invalid_metadata_do_not_fall_back_to_head(self):
        cases = (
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
