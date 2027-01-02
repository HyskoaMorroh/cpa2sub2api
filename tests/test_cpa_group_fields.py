import unittest

from dynamic_source_contract import (
    ContractError,
    derive_cpa_layout,
    normalize_document,
    validate_document,
)


CONFIG_V8_BASE = """package config

type configPath struct {
    old     string
    current string
}

var v8KeyFamilies = []configPath{
    {"gemini-api-key", "gemini"}, {"interactions-api-key", "interactions"},
    {"vertex-api-key", "vertex"}, {"codex-api-key", "codex"},
    {"claude-api-key", "claude"}, {"xai-api-key", "xai"}, {"meta-api-key", "meta"},
    {"openai-compatibility", "openai-compatibility"},
}

var v8ClientPaths = []configPath{
    {"providers.gemini-key.legacy", "client.gemini-key.legacy"},
}

var v8SharedPaths = []configPath{
    {"providers.gemini-key.legacy", "upstream.gemini-key.legacy"},
}

func buildV8Paths() []configPath {
    prefixes := []configPath{
        {"api-keys", "api-keys"},
        {"gemini-api-key", "gemini-api-key"},
        {"interactions-api-key", "interactions-api-key"},
        {"vertex-api-key", "vertex-api-key"},
        {"codex-api-key", "codex-api-key"},
        {"claude-api-key", "claude-api-key"},
        {"xai-api-key", "xai-api-key"},
        {"meta-api-key", "meta-api-key"},
        {"openai-compatibility", "openai-compatibility"},
    }
    return prefixes
}

var sharedKeyFields = map[string]bool{
    "account-id": true, "priority": true, "prefix": true, "proxy-url": true, "headers": true,
    "models": true, "excluded-models": true, "disable-cooling": true,
    "request-retry": true, "request-scoped-errors": true,
    "connection-pool": true,
}

func ExpandV8Groups(groups *yaml.Node, provider string) (*yaml.Node, error) {
    for i := 0; i < len(groups.Content); i += 2 {
        field := groups.Content[i].Value
        if field == "connection-pool" {
            _ = field
        }
        key := groups.Content[i+1]
        if key.Content[i+1].Tag == "!!null" {
            continue
        }
    }
    return groups, nil
}
"""


ALLOWED_V8_GROUP_FIELD = """
func IsAllowedV8GroupField(provider, field string) bool {
    if sharedKeyFields[field] {
        return true
    }
    if provider == "vertex" && field == "stream-function-call-arguments" {
        return true
    }
    if (provider == "gemini" || provider == "interactions") && field == "allow-vertex-signatures" {
        return true
    }
    return provider == "codex" && field == "disable-image-generation"
}
"""


CONFIG_TYPES = """package config

type Config struct {
    APIKeys             []string                `yaml:"api-keys" json:"api-keys"`
    GeminiKey           []GeminiKey             `yaml:"gemini-api-key" json:"gemini-api-key"`
    InteractionsKey     []GeminiKey             `yaml:"interactions-api-key" json:"interactions-api-key"`
    VertexCompatKey     []VertexCompatKey       `yaml:"vertex-api-key" json:"vertex-api-key"`
    CodexKey            []CodexKey              `yaml:"codex-api-key" json:"codex-api-key"`
    ClaudeKey           []ClaudeKey             `yaml:"claude-api-key" json:"claude-api-key"`
    XAIKey              []XAIKey                `yaml:"xai-api-key" json:"xai-api-key"`
    MetaKey             []MetaKey               `yaml:"meta-api-key" json:"meta-api-key"`
    OpenAICompatibility []OpenAICompatibility   `yaml:"openai-compatibility" json:"openai-compatibility"`
}

type GeminiKey struct {
    APIKey              string `yaml:"api-key" json:"api-key"`
    AllowVertexSignatures bool `yaml:"allow-vertex-signatures,omitempty" json:"allow-vertex-signatures,omitempty"`
}

type VertexCompatKey struct {
    APIKey                     string `yaml:"api-key" json:"api-key"`
    StreamFunctionCallArguments bool `yaml:"stream-function-call-arguments,omitempty" json:"stream-function-call-arguments,omitempty"`
}

type CodexKey struct {
    APIKey                string                     `yaml:"api-key" json:"api-key"`
    DisableImageGeneration *DisableImageGenerationMode `yaml:"disable-image-generation,omitempty" json:"disable-image-generation,omitempty"`
}

type ClaudeKey struct {
    APIKey string `yaml:"api-key" json:"api-key"`
}

type XAIKey struct {
    APIKey string `yaml:"api-key" json:"api-key"`
}

type MetaKey struct {
    APIKey string `yaml:"api-key" json:"api-key"`
}

type OpenAICompatibility struct {
    APIKey string `yaml:"api-key" json:"api-key"`
}
"""


def source_texts(v8=None, types=None):
    return {
        "internal/config/config_v8.go": CONFIG_V8_BASE + ALLOWED_V8_GROUP_FIELD if v8 is None else v8,
        "internal/config/config_types.go": CONFIG_TYPES if types is None else types,
    }


def report_for(layout):
    return {"contracts": {"cpa": {"derived": layout}}}


def valid_document():
    return {
        "api-keys": {
            "vertex": [{
                "name": "vertex-group",
                "base-url": "https://vertex.example.invalid",
                "stream-function-call-arguments": False,
                "keys": [
                    {"api-key": "vertex-inherit"},
                    {"api-key": "vertex-override", "stream-function-call-arguments": True},
                    {"api-key": "vertex-null", "stream-function-call-arguments": None},
                ],
            }],
            "gemini": [{
                "name": "gemini-group",
                "base-url": "https://gemini.example.invalid",
                "allow-vertex-signatures": True,
                "keys": [
                    {"api-key": "gemini-inherit"},
                    {"api-key": "gemini-override", "allow-vertex-signatures": False},
                    {"api-key": "gemini-null", "allow-vertex-signatures": None},
                ],
            }],
            "interactions": [{
                "name": "interactions-group",
                "base-url": "https://interactions.example.invalid",
                "allow-vertex-signatures": True,
                "keys": [{"api-key": "interactions-inherit"}],
            }],
            "codex": [{
                "name": "codex-group",
                "base-url": "https://codex.example.invalid",
                "disable-image-generation": "chat",
                "keys": [
                    {"api-key": "codex-inherit"},
                    {"api-key": "codex-false", "disable-image-generation": False},
                    {"api-key": "codex-zero", "disable-image-generation": 0},
                    {"api-key": "codex-passthrough", "disable-image-generation": "passthrough"},
                    {"api-key": "codex-null", "disable-image-generation": None},
                ],
            }],
        }
    }


class CPAGroupFieldTests(unittest.TestCase):
    def test_latest_is_allowed_v8_group_field_is_parsed(self):
        layout = derive_cpa_layout(source_texts())

        self.assertEqual(layout["provider_group_fields"], {
            "codex": ["disable-image-generation"],
            "gemini": ["allow-vertex-signatures"],
            "interactions": ["allow-vertex-signatures"],
            "vertex": ["stream-function-call-arguments"],
        })

    def test_legacy_source_without_provider_group_function_has_no_extras(self):
        layout = derive_cpa_layout(source_texts(v8=CONFIG_V8_BASE))

        self.assertEqual(layout["provider_group_fields"], {})

    def test_renamed_provider_and_field_are_derived_without_name_lists(self):
        v8 = (CONFIG_V8_BASE + ALLOWED_V8_GROUP_FIELD)
        v8 = v8.replace('{"vertex-api-key", "vertex"}', '{"orion-api-key", "orion"}')
        v8 = v8.replace('{"vertex-api-key", "vertex-api-key"}', '{"orion-api-key", "orion-api-key"}')
        v8 = v8.replace(
            'provider == "vertex" && field == "stream-function-call-arguments"',
            'provider == "orion" && field == "custom-toggle"',
        )
        types = CONFIG_TYPES.replace(
            'type VertexCompatKey struct {', 'type OrionKey struct {'
        ).replace(
            '[]VertexCompatKey', '[]OrionKey'
        ).replace(
            'yaml:"vertex-api-key"', 'yaml:"orion-api-key"'
        ).replace(
            'yaml:"stream-function-call-arguments,omitempty"',
            'yaml:"custom-toggle,omitempty"',
        )
        layout = derive_cpa_layout(source_texts(v8=v8, types=types))

        self.assertEqual(layout["provider_group_fields"]["orion"], ["custom-toggle"])
        self.assertNotIn("vertex", layout["provider_group_fields"])
        report = report_for(layout)
        document = {"api-keys": {"orion": [{
            "name": "orion-group", "base-url": "https://orion.example.invalid",
            "custom-toggle": True, "keys": [{"api-key": "orion-key"}],
        }]}}
        self.assertEqual(validate_document(document, report), [])

    def test_unknown_is_allowed_v8_group_field_syntax_fails_closed(self):
        v8 = CONFIG_V8_BASE + ALLOWED_V8_GROUP_FIELD.replace(
            '    if (provider == "gemini" || provider == "interactions")',
            '    if isTrustedProvider(provider) {\n        return true\n    }\n'
            '    if (provider == "gemini" || provider == "interactions")',
        )

        with self.assertRaises(ContractError):
            derive_cpa_layout(source_texts(v8=v8))

    def test_valid_provider_group_fields_pass_validation(self):
        layout = derive_cpa_layout(source_texts())

        self.assertEqual(validate_document(valid_document(), report_for(layout)), [])

    def test_wrong_provider_unknown_provider_and_unknown_field_are_rejected(self):
        layout = derive_cpa_layout(source_texts())
        report = report_for(layout)
        cases = {
            "wrong-provider": {"api-keys": {"codex": [{
                "name": "codex-group", "base-url": "https://codex.example.invalid",
                "stream-function-call-arguments": True, "keys": [{"api-key": "k"}],
            }]}},
            "unknown-provider": {"api-keys": {"unknown-provider": [{
                "name": "unknown-group", "base-url": "https://unknown.example.invalid",
                "keys": [{"api-key": "k"}],
            }]}},
            "unknown-field": {"api-keys": {"vertex": [{
                "name": "vertex-group", "base-url": "https://vertex.example.invalid",
                "not-a-group-field": True, "keys": [{"api-key": "k"}],
            }]}},
        }
        for name, document in cases.items():
            with self.subTest(name=name):
                self.assertTrue(validate_document(document, report))
                with self.assertRaises(ContractError):
                    normalize_document(document, report)

    def test_normalize_inherits_provider_defaults_and_preserves_key_overrides(self):
        layout = derive_cpa_layout(source_texts())
        report = report_for(layout)

        normalized = normalize_document(valid_document(), report)

        def by_key(section):
            return {entry["api-key"]: entry for entry in normalized[section]}

        vertex = by_key("vertex-api-key")
        self.assertIs(vertex["vertex-inherit"]["stream-function-call-arguments"], False)
        self.assertIs(vertex["vertex-override"]["stream-function-call-arguments"], True)
        self.assertIs(vertex["vertex-null"]["stream-function-call-arguments"], False)

        gemini = by_key("gemini-api-key")
        self.assertIs(gemini["gemini-inherit"]["allow-vertex-signatures"], True)
        self.assertIs(gemini["gemini-override"]["allow-vertex-signatures"], False)
        self.assertIs(gemini["gemini-null"]["allow-vertex-signatures"], True)

        interactions = by_key("interactions-api-key")
        self.assertIs(interactions["interactions-inherit"]["allow-vertex-signatures"], True)

        codex = by_key("codex-api-key")
        self.assertEqual(codex["codex-inherit"]["disable-image-generation"], "chat")
        self.assertIs(codex["codex-false"]["disable-image-generation"], False)
        self.assertEqual(codex["codex-zero"]["disable-image-generation"], 0)
        self.assertEqual(codex["codex-passthrough"]["disable-image-generation"], "passthrough")
        self.assertEqual(codex["codex-null"]["disable-image-generation"], "chat")


if __name__ == "__main__":
    unittest.main()
