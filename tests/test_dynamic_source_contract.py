import json
import unittest
from unittest.mock import patch

from dynamic_source_contract import (
    CPA_GROUP_EXPANSION_RE,
    ContractError,
    derive_model_catalog,
    derive_model_prefix,
    derive_native_openai_response_mapping,
    resolve_revision,
)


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

    @staticmethod
    def _latest_cpa_catalogue_texts():
        definitions = "\n".join([
            "package registry",
            "",
            "import (",
            '    "strings"',
            '    "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/modelcatalog"',
            ")",
            "",
            "type staticModelsJSON struct {",
            "    modelcatalog.CodexPlans[ModelInfo, *ModelInfo]",
            '    Copilot     []*ModelInfo `json:"copilot"`',
            '    Claude      []*ModelInfo `json:"claude"`',
            '    Gemini      []*ModelInfo `json:"gemini"`',
            '    Vertex      []*ModelInfo `json:"vertex"`',
            '    AIStudio    []*ModelInfo `json:"aistudio"`',
            '    Kimi        []*ModelInfo `json:"kimi"`',
            '    Antigravity []*ModelInfo `json:"antigravity"`',
            '    XAI         []*ModelInfo `json:"xai"`',
            '    Devin       []*ModelInfo `json:"devin"`',
            '    Meta        []*ModelInfo `json:"meta"`',
            '    GoogleUltra []*ModelInfo `json:"google-ultra"`',
            "}",
            "",
            "func GetGoogleUltraModels() []*ModelInfo {",
            "    if models := getModels().GoogleUltra; len(models) > 0 {",
            "        return cloneModelInfos(models)",
            "    }",
            "    return defaultGoogleUltraModels()",
            "}",
            "",
            "func GetStaticModelDefinitionsByChannel(channel string) []*ModelInfo {",
            "    return cloneModelInfos(staticModelDefinitionsByChannel(strings.ToLower(strings.TrimSpace(channel))))",
            "}",
            "",
            "func staticModelDefinitionsByChannel(channel string) []*ModelInfo {",
            "    data := getModels()",
            "    if data == nil {",
            "        data = &staticModelsJSON{}",
            "    }",
            "    switch channel {",
            '    case "claude":',
            "        return data.Claude",
            '    case "gemini", "gemini-interactions":',
            "        return data.Gemini",
            '    case "vertex":',
            "        return data.Vertex",
            '    case "aistudio":',
            "        return data.AIStudio",
            '    case "codex":',
            "        return WithCodexBuiltins(data.CodexPro)",
            '    case "kimi", "kimi-ai", "kimi.ai", "kimi.com":',
            "        return data.Kimi",
            '    case "antigravity":',
            "        return data.Antigravity",
            '    case "xai", "x-ai", "grok":',
            "        return WithXAIBuiltins(data.XAI)",
            '    case "copilot":',
            "        return data.Copilot",
            '    case "devin":',
            "        return devinModelDefinitions()",
            '    case "meta", "muse":',
            "        return data.Meta",
            '    case "google-ultra":',
            "        return GetGoogleUltraModels()",
            "    default:",
            "        return nil",
            "    }",
            "}",
        ])
        codex = "\n".join([
            "package modelcatalog",
            "",
            "type CodexPlans[T any, M CodexPlanModel[T]] struct {",
            '    CodexFree []M `json:"codex-free"`',
            '    CodexTeam []M `json:"codex-team"`',
            '    CodexPlus []M `json:"codex-plus"`',
            '    CodexPro  []M `json:"codex-pro"`',
            "}",
        ])
        return {
            "internal/registry/model_definitions.go": definitions,
            "internal/registry/model_updater.go": (
                "package registry\n//go:embed models/models.json\nvar modelData []byte\n"
            ),
            "internal/registry/models/models.json": json.dumps({
                "copilot": [{"id": "copilot-test"}],
                "claude": [{"id": "claude-test"}],
                "gemini": [{"id": "gemini-test"}],
                "vertex": [{"id": "vertex-test"}],
                "aistudio": [{"id": "aistudio-test"}],
                "kimi": [{"id": "kimi-test"}],
                "antigravity": [{"id": "antigravity-test"}],
                "xai": [{"id": "xai-test"}],
                "meta": [{"id": "meta-test"}],
                "google-ultra": [{"id": "google-ultra-test"}],
                "codex-free": [{"id": "gpt-6-chat-thinking"}],
                "codex-team": [{"id": "gpt-6.3-astra"}],
                "codex-plus": [{"id": "gpt-6.3-astra"}],
                "codex-pro": [{"id": "gpt-6.3-astra"}, {"id": "gpt-6.2-astra"}],
            }),
            "sdk/cliproxy/modelcatalog/codex.go": codex,
        }

    def test_latest_generic_codex_plan_embedding_is_parsed_from_its_json_tags(self):
        texts = self._latest_cpa_catalogue_texts()

        catalogue, evidence = derive_model_catalog(texts, {"CodexPro": "codex"})

        self.assertEqual(catalogue["CodexPro"], [
            {"name": "gpt-6.3-astra"}, {"name": "gpt-6.2-astra"},
        ])
        self.assertEqual(evidence["channels"]["codex"], "codex-pro")
        self.assertIn("sdk/cliproxy/modelcatalog/codex.go", evidence["source_files"])
        self.assertFalse(evidence["includes_runtime_added_builtins"])
        self.assertNotIn("gpt-image-2", [item["name"] for item in catalogue["CodexPro"]])

    def test_codex_plan_json_tags_are_not_fixed_to_the_current_names(self):
        texts = self._latest_cpa_catalogue_texts()
        codex = texts["sdk/cliproxy/modelcatalog/codex.go"]
        for old, new in (("codex-free", "plan-free"), ("codex-team", "plan-team"),
                         ("codex-plus", "plan-plus"), ("codex-pro", "plan-pro")):
            codex = codex.replace(old, new)
        texts["sdk/cliproxy/modelcatalog/codex.go"] = codex
        groups = json.loads(texts["internal/registry/models/models.json"])
        groups["plan-free"] = groups.pop("codex-free")
        groups["plan-team"] = groups.pop("codex-team")
        groups["plan-plus"] = groups.pop("codex-plus")
        groups["plan-pro"] = groups.pop("codex-pro")
        texts["internal/registry/models/models.json"] = json.dumps(groups)

        catalogue, evidence = derive_model_catalog(texts, {"CodexPro": "codex"})

        self.assertEqual(catalogue["CodexPro"], [
            {"name": "gpt-6.3-astra"}, {"name": "gpt-6.2-astra"},
        ])
        self.assertEqual(evidence["channels"]["codex"], "plan-pro")

    def test_explicit_codex_plan_fields_remain_supported_with_builtins(self):
        definitions = "\n".join([
            "package registry",
            "type staticModelsJSON struct {",
            '    CodexPro []*ModelInfo `json:"codex-pro"`',
            "}",
            "func GetStaticModelDefinitionsByChannel(channel string) []*ModelInfo {",
            "    return cloneModelInfos(staticModelDefinitionsByChannel(strings.ToLower(strings.TrimSpace(channel))))",
            "}",
            "func staticModelDefinitionsByChannel(channel string) []*ModelInfo {",
            "    data := getModels()",
            "    if data == nil { data = &staticModelsJSON{} }",
            "    switch channel {",
            '    case "codex": return WithCodexBuiltins(data.CodexPro)',
            "    default: return nil",
            "    }",
            "}",
        ])
        texts = {
            "internal/registry/model_definitions.go": definitions,
            "internal/registry/model_updater.go": (
                "package registry\n//go:embed models/models.json\nvar modelData []byte\n"
            ),
            "internal/registry/models/models.json": '{"codex-pro":[{"id":"gpt-6.3-astra"}]}',
        }

        catalogue, evidence = derive_model_catalog(texts, {"CodexPro": "codex"})

        self.assertEqual(catalogue, {"CodexPro": [{"name": "gpt-6.3-astra"}]})
        self.assertEqual(evidence["channels"]["codex"], "codex-pro")

    def test_generic_codex_plan_embedding_fails_closed_when_its_source_is_missing(self):
        texts = self._latest_cpa_catalogue_texts()
        del texts["sdk/cliproxy/modelcatalog/codex.go"]

        with self.assertRaises(ContractError):
            derive_model_catalog(texts, {"CodexPro": "codex"})

    def test_unknown_model_catalogue_embedding_fails_closed(self):
        texts = self._latest_cpa_catalogue_texts()
        definitions = texts["internal/registry/model_definitions.go"].replace(
            "modelcatalog.CodexPlans[ModelInfo, *ModelInfo]",
            "modelcatalog.UnknownPlans[ModelInfo, *ModelInfo]",
        )
        texts["internal/registry/model_definitions.go"] = definitions

        with self.assertRaises(ContractError):
            derive_model_catalog(texts, {"CodexPro": "codex"})

    @staticmethod
    def _sub2api_forward_text():
        return "\n".join([
            "package service",
            "",
            "func (s *OpenAIGatewayService) Forward(ctx context.Context) (*openaiStreamingResult, error) {",
            "    originalModel := reqModel",
            "    passthroughEnabled := true",
            "    if passthroughEnabled {",
            "        return s.forwardOpenAIPassthrough(ctx, reqModel)",
            "    }",
            "    upstreamModel := reqModel",
            "    reasoningEffortValue := \"\"",
            "    streamResult, err := s.handleStreamingResponseWithReasoning(ctx, resp, c, account, startTime, originalModel, upstreamModel, reasoningEffortValue)",
            "    _ = streamResult",
            "    _ = err",
            "    nonStreamResult, err := s.handleNonStreamingResponse(ctx, resp, c, account, originalModel, upstreamModel)",
            "    _ = nonStreamResult",
            "    return nil, err",
            "}",
        ])

    @staticmethod
    def _sub2api_request_text():
        return "\n".join([
            "package service",
            "",
            "func (s *OpenAIGatewayService) replaceModelInResponseBody(body []byte, fromModel, toModel string) []byte {",
            "    if fromModel == \"\" || toModel == \"\" || fromModel == toModel || !gjson.ValidBytes(body) {",
            "        return body",
            "    }",
            "    if m := gjson.GetBytes(body, \"model\"); m.Type == gjson.String {",
            "        newBody, err := sjson.SetBytes(body, \"model\", toModel)",
            "        if err != nil {",
            "            return body",
            "        }",
            "        return newBody",
            "    }",
            "    return body",
            "}",
        ])

    @staticmethod
    def _sub2api_response_common_text():
        return "\n".join([
            "package service",
            "",
            "func (s *OpenAIGatewayService) handleStreamingResponseWithReasoning(ctx context.Context, resp *http.Response, c *gin.Context, account *Account, startTime time.Time, originalModel, mappedModel, reasoningEffort string) (*openaiStreamingResult, error) {",
            "    line := \"\"",
            "    line = s.replaceModelInSSELine(line, mappedModel, originalModel)",
            "    return nil, nil",
            "}",
            "",
            "func (s *OpenAIGatewayService) replaceModelInSSELine(line, fromModel, toModel string) string {",
            "    if fromModel == \"\" || toModel == \"\" || fromModel == toModel {",
            "        return line",
            "    }",
            "    data, ok := extractOpenAISSEDataLine(line)",
            "    if !ok || !gjson.Valid(data) {",
            "        return line",
            "    }",
            "    updated := data",
            "    for _, path := range []string{\"model\", \"response.model\"} {",
            "        if m := gjson.Get(updated, path); m.Type == gjson.String {",
            "            var err error",
            "            updated, err = sjson.Set(updated, path, toModel)",
            "            if err != nil {",
            "                return line",
            "            }",
            "        }",
            "    }",
            "    if updated == data {",
            "        return line",
            "    }",
            "    return \"data: \" + updated",
            "}",
        ])

    @staticmethod
    def _sub2api_latest_response_text():
        return DynamicSourceContractTests._sub2api_response_common_text() + "\n" + "\n".join([
            "",
            "type openAINonStreamingOptions struct {",
            "    convertGrokCompact bool",
            "    bridgeSSE          bool",
            "}",
            "",
            "func (s *OpenAIGatewayService) handleNonStreamingResponse(ctx context.Context, resp *http.Response, c *gin.Context, account *Account, originalModel, mappedModel string) (*openaiNonStreamingResult, error) {",
            "    return s.handleNonStreamingResponseWithOptions(ctx, resp, c, account, originalModel, mappedModel, openAINonStreamingOptions{",
            "        convertGrokCompact: account != nil && account.IsGrok() && isOpenAIResponsesCompactPath(c),",
            "    })",
            "}",
            "",
            "func (s *OpenAIGatewayService) handleNonStreamingResponseWithOptions(ctx context.Context, resp *http.Response, c *gin.Context, account *Account, originalModel, mappedModel string, opts openAINonStreamingOptions) (*openaiNonStreamingResult, error) {",
            "    body, err := ReadUpstreamResponseBody(resp.Body, s.cfg, c, openAITooLargeError)",
            "    if err != nil {",
            "        return nil, err",
            "    }",
            "    observer := upstreamResponseModelObserverFromContext(c)",
            "    if observer == nil {",
            "        observer = beginUpstreamResponseModelObservation(c)",
            "    }",
            "    if bodyHasSSEFraming(body) {",
            "        observeOpenAISSEBody(observer, string(body))",
            "    } else {",
            "        observer.ObserveOpenAI(body, strings.TrimSpace(gjson.GetBytes(body, \"type\").String()))",
            "    }",
            "    bodyLooksLikeSSE := bodyHasSSEFraming(body)",
            "    if isEventStreamResponse(resp.Header) {",
            "        if bodyLooksLikeSSE {",
            "            return s.handleSSEToJSONWithOptions(resp, c, account, body, originalModel, mappedModel, opts)",
            "        }",
            "        if _, usageOK := extractOpenAIUsageFromJSONBytes(body); !usageOK {",
            "            return s.handleSSEToJSONWithOptions(resp, c, account, body, originalModel, mappedModel, opts)",
            "        }",
            "    }",
            "    if account.Type == AccountTypeOAuth && bodyLooksLikeSSE {",
            "        return s.handleSSEToJSONWithOptions(resp, c, account, body, originalModel, mappedModel, opts)",
            "    }",
            "    if opts.convertGrokCompact && !bodyLooksLikeSSE {",
            "        body, err = convertGrokResponseToOpenAICompact(body)",
            "        if err != nil {",
            "            return nil, fmt.Errorf(\"convert Grok compact response: %w\", err)",
            "        }",
            "    }",
            "    usageValue, usageOK := extractOpenAIUsageFromJSONBytes(body)",
            "    if !usageOK {",
            "        if bodyLooksLikeSSE {",
            "            return s.handleSSEToJSONWithOptions(resp, c, account, body, originalModel, mappedModel, opts)",
            "        }",
            "        return nil, fmt.Errorf(\"parse response: invalid json response\")",
            "    }",
            "    usage := &usageValue",
            "    logOpenAISuccessMissingUsage(ctx, c, account, resp, usage, \"json\", false)",
            "    MarkOpenAIUpstreamSafetyEvent(c, resp.StatusCode, body, resp.Header.Get(\"x-request-id\"))",
            "    if originalModel != mappedModel {",
            "        body = s.replaceModelInResponseBody(body, mappedModel, originalModel)",
            "    }",
            "    body, err = restoreGrokResponsesClientToolPayload(c, body)",
            "    if err != nil {",
            "        return nil, fmt.Errorf(\"restore Grok Responses client tool response: %w\", err)",
            "    }",
            "    body, err = restoreOpenAIResponsesClientToolPayload(c, body)",
            "    if err != nil {",
            "        return nil, fmt.Errorf(\"restore OpenAI Responses client tool response: %w\", err)",
            "    }",
            "    body, err = restoreOpenAIResponsesNamespacePayload(c, body)",
            "    if err != nil {",
            "        return nil, fmt.Errorf(\"restore OpenAI namespace response: %w\", err)",
            "    }",
            "    body = restoreCodexToolNamesFromContext(c, body)",
            "    body = restoreOpenAIResponsesInstructionsEchoInResponse(c, body)",
            "    body = ensureOpenAIResponseObjectCreatedAt(body)",
            "    responseheaders.WriteFilteredHeaders(c.Writer.Header(), resp.Header, s.responseHeaderFilter)",
            "    s.relayOpenAICodexTurnState(c, account, resp.Header)",
            "    contentType := \"application/json\"",
            "    if s.cfg != nil && !s.cfg.Security.ResponseHeaders.Enabled {",
            "        if upstreamType := resp.Header.Get(\"Content-Type\"); upstreamType != \"\" {",
            "            contentType = upstreamType",
            "        }",
            "    }",
            "    if isEventStreamResponse(resp.Header) {",
            "        contentType = \"application/json\"",
            "        c.Writer.Header().Set(\"Content-Type\", contentType)",
            "    }",
            "    if !writeOpenAICompactSSEBridgeWithStream(c, resp.StatusCode, body, opts.bridgeSSE) {",
            "        c.Data(resp.StatusCode, contentType, body)",
            "    }",
            "    return &openaiNonStreamingResult{",
            "        OpenAIUsage:      usage,",
            "        usage:            usage,",
            "        responseID:       extractOpenAIResponseIDFromJSONBytes(body),",
            "        imageCount:       countOpenAIResponseImageOutputsFromJSONBytes(body),",
            "        imageOutputSizes: collectOpenAIResponseImageOutputSizesFromJSONBytes(body),",
            "        searchCount:      countGrokNativeSearchCallsFromJSONBytes(body),",
            "    }, nil",
            "}",
        ])

    def _sub2api_texts(self, response):
        return {
            "backend/internal/service/openai_gateway_forward.go": self._sub2api_forward_text(),
            "backend/internal/service/openai_gateway_response_handling.go": response,
            "backend/internal/service/openai_gateway_request_body.go": self._sub2api_request_text(),
        }

    def test_latest_non_streaming_options_wrapper_is_proven(self):
        derived = derive_native_openai_response_mapping(
            self._sub2api_texts(self._sub2api_latest_response_text())
        )

        self.assertTrue(derived["verified"])
        self.assertEqual(derived["json_paths"], ["model"])
        self.assertEqual(derived["sse_paths"], ["model", "response.model"])

    def test_legacy_direct_non_streaming_response_mapping_remains_supported(self):
        response = self._sub2api_response_common_text() + "\n" + "\n".join([
            "",
            "func (s *OpenAIGatewayService) handleNonStreamingResponse(ctx context.Context, resp *http.Response, c *gin.Context, account *Account, originalModel, mappedModel string) (*openaiNonStreamingResult, error) {",
            "    body, err := ReadUpstreamResponseBody(resp.Body, s.cfg, c, openAITooLargeError)",
            "    if err != nil {",
            "        return nil, err",
            "    }",
            "    if originalModel != mappedModel {",
            "        body = s.replaceModelInResponseBody(body, mappedModel, originalModel)",
            "    }",
            "    return &openaiNonStreamingResult{responseID: extractOpenAIResponseIDFromJSONBytes(body)}, nil",
            "}",
        ])

        derived = derive_native_openai_response_mapping(self._sub2api_texts(response))

        self.assertTrue(derived["verified"])

    def test_non_streaming_wrapper_replacement_argument_order_is_enforced(self):
        response = self._sub2api_latest_response_text().replace(
            "body = s.replaceModelInResponseBody(body, mappedModel, originalModel)",
            "body = s.replaceModelInResponseBody(body, originalModel, mappedModel)",
        )

        with self.assertRaises(ContractError):
            derive_native_openai_response_mapping(self._sub2api_texts(response))

    def test_non_streaming_replacement_condition_cannot_depend_on_options(self):
        response = self._sub2api_latest_response_text().replace(
            "if originalModel != mappedModel {",
            "if opts.bridgeSSE && originalModel != mappedModel {",
        )

        with self.assertRaises(ContractError):
            derive_native_openai_response_mapping(self._sub2api_texts(response))

    def test_non_streaming_wrapper_must_be_a_single_unbranched_return(self):
        response = self._sub2api_latest_response_text().replace(
            "    return s.handleNonStreamingResponseWithOptions(",
            "    if originalModel != mappedModel {\n        return s.handleNonStreamingResponseWithOptions(",
        ).replace(
            "        convertGrokCompact: account != nil && account.IsGrok() && isOpenAIResponsesCompactPath(c),\n    })",
            "        convertGrokCompact: account != nil && account.IsGrok() && isOpenAIResponsesCompactPath(c),\n        })\n    }\n    return nil, nil",
        )

        with self.assertRaises(ContractError):
            derive_native_openai_response_mapping(self._sub2api_texts(response))

    def test_non_streaming_unknown_options_fail_closed(self):
        response = self._sub2api_latest_response_text().replace(
            "        convertGrokCompact: account != nil && account.IsGrok() && isOpenAIResponsesCompactPath(c),",
            "        unknownOption: true,",
        )

        with self.assertRaises(ContractError):
            derive_native_openai_response_mapping(self._sub2api_texts(response))

    def test_non_streaming_declared_option_cannot_bypass_replacement(self):
        response = self._sub2api_latest_response_text().replace(
            "    bridgeSSE          bool",
            "    bridgeSSE          bool\n    skipMapping        bool",
        ).replace(
            "        convertGrokCompact: account != nil && account.IsGrok() && isOpenAIResponsesCompactPath(c),",
            "        convertGrokCompact: account != nil && account.IsGrok() && isOpenAIResponsesCompactPath(c),\n        skipMapping: true,",
        ).replace(
            "    if originalModel != mappedModel {",
            "    if opts.skipMapping {\n        return nil, nil\n    }\n    if originalModel != mappedModel {",
        )

        with self.assertRaises(ContractError):
            derive_native_openai_response_mapping(self._sub2api_texts(response))

    def test_latest_publication_model_prefix_function_is_derived(self):
        source = """package publication
func ApplyModelPrefixes(models []*ModelInfo, prefix string, forceModelPrefix bool) []*ModelInfo {
    trimmedPrefix := strings.TrimSpace(prefix)
    if trimmedPrefix == "" || len(models) == 0 {
        return models
    }
    explicitNames := make(map[string]struct{})
    if !forceModelPrefix {
        for _, model := range models {
            if model != nil && model.SourceModelID != "" {
                explicitNames[strings.TrimSpace(model.ID)] = struct{}{}
            }
        }
    }
    out := make([]*ModelInfo, 0, len(models)*2)
    seen := make(map[string]struct{}, len(models)*2)
    addModel := func(model *ModelInfo) {
        id := strings.TrimSpace(model.ID)
        if _, exists := seen[id]; exists {
            return
        }
        seen[id] = struct{}{}
        out = append(out, model)
    }
    for _, model := range models {
        baseID := strings.TrimSpace(model.ID)
        if !forceModelPrefix || trimmedPrefix == baseID {
            addModel(model)
        }
        prefixedID := trimmedPrefix + "/" + baseID
        if _, exists := explicitNames[prefixedID]; exists {
            continue
        }
        clone := registry.CloneModelInfo(model)
        clone.ID = prefixedID
        addModel(clone)
    }
    return out
}
"""
        texts = {"sdk/cliproxy/modelcatalog/publication/routes.go": source}
        structs = {"Config": {"force-model-prefix": {
            "source_field": "ForceModelPrefix", "type": "bool"}}}
        derived = derive_model_prefix(
            texts, structs, {"force-model-prefix": "routing.force-model-prefix"}, {})

        self.assertTrue(derived["verified"])
        self.assertEqual(derived["separator"], "/")
        self.assertEqual(derived["source_file"],
                         "sdk/cliproxy/modelcatalog/publication/routes.go")
        self.assertTrue(derived["reserve_names_with_source_model_id"])
        self.assertNotIn("preserve_already_prefixed", derived)

        texts["sdk/cliproxy/service_models.go"] = source.replace(
            "ApplyModelPrefixes", "applyModelPrefixes")
        with self.assertRaises(ContractError):
            derive_model_prefix(texts, structs, {}, {})


if __name__ == "__main__":
    unittest.main()
