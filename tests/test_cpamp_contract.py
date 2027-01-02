import unittest

import cpamp_contract


CONFIG_FILE = """/**
 * 配置文件相关 API（/config.yaml）
 */

import { apiClient } from './client';
import { runV8WithFallback, v8FirstPut, withV8RequestConfig } from './v8Fallback';

export const configFileApi = {
  async fetchConfigYaml(): Promise<string> {
    const response = await runV8WithFallback({
      v8: () =>
        apiClient.getRaw(
          '/config.yaml',
          withV8RequestConfig({
            responseType: 'text',
            headers: { Accept: 'application/yaml, text/yaml, text/plain' },
          })
        ),
      v0: () =>
        apiClient.getRaw('/config.yaml', {
          responseType: 'text',
          headers: { Accept: 'application/yaml, text/yaml, text/plain' },
        }),
    });
    const data: unknown = response.data;
    if (typeof data === 'string') return data;
    if (data === undefined || data === null) return '';
    return String(data);
  },

  async saveConfigYaml(content: string): Promise<void> {
    await v8FirstPut('/config.yaml', '/config.yaml', content, content, {
      headers: {
        'Content-Type': 'application/yaml',
        Accept: 'application/json, text/plain, */*',
      },
    });
  },
};
"""


V8_SUPPORT = """
import type { AxiosRequestConfig, AxiosResponse } from 'axios';
import { apiClient, type ScopedApiRequestConfig } from './client';

const rewriteToV8ManagementBaseUrl = (apiBase: string): string => {
  const normalized = apiBase.trim().replace(/\\/+$/, '');
  if (!normalized) return '';
  return normalized.replace(/\\/v0\\/management$/i, '/v8/management');
};

const rewriteToV0ManagementBaseUrl = (apiBase: string): string => {
  const normalized = apiBase.trim().replace(/\\/+$/, '');
  if (!normalized) return '';
  return normalized.replace(/\\/v8\\/management$/i, '/v0/management');
};

export type V8RequestConfig = AxiosRequestConfig & Partial<ScopedApiRequestConfig>;

const stripIfMatchHeaders = (
  headers: AxiosRequestConfig['headers']
): AxiosRequestConfig['headers'] => {
  if (!headers || typeof headers !== 'object') return headers;
  const next: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(headers)) {
    if (key.toLowerCase() === 'if-match') continue;
    next[key] = value;
  }
  return next as AxiosRequestConfig['headers'];
};

export const withV8RequestConfig = (config?: V8RequestConfig): ScopedApiRequestConfig => {
  const next: ScopedApiRequestConfig = {
    ...(config || {}),
    cpampV8Namespace: true,
  };
  if (typeof config?.baseURL === 'string' && config.baseURL.trim()) {
    next.baseURL = rewriteToV8ManagementBaseUrl(config.baseURL);
  }
  return next;
};

export const withV0FallbackRequestConfig = (
  config?: V8RequestConfig
): AxiosRequestConfig | undefined => {
  if (!config) return undefined;
  const next: V8RequestConfig = { ...config };
  delete next.cpampV8Namespace;
  if (typeof next.baseURL === 'string' && next.baseURL.trim()) {
    next.baseURL = rewriteToV0ManagementBaseUrl(next.baseURL);
  }
  if (next.headers) {
    next.headers = stripIfMatchHeaders(next.headers);
  }
  return next;
};

export async function runV8WithFallback<T>(options: {
  v8: () => Promise<T>;
  v0: () => Promise<T>;
  isConfigLeaf?: boolean;
  onOmittedConfigLeaf?: (error: unknown) => T | Promise<T>;
}): Promise<T> {
  const startEpoch = apiClient.getConnectionEpoch?.();
  const assertCurrentConnection = () => {
    if (startEpoch !== undefined && apiClient.getConnectionEpoch() !== startEpoch) {
      throw new Error('Connection changed during v8 fallback operation');
    }
  };
  try {
    return await options.v8();
  } catch (error) {
    await normalizeV8FallbackErrorPayload(error);
    if (options.isConfigLeaf && options.onOmittedConfigLeaf && isOmittedV8ConfigLeafError(error)) {
      assertCurrentConnection();
      return options.onOmittedConfigLeaf(error);
    }
    if (isSafeV8FallbackError(error, { isConfigLeaf: options.isConfigLeaf })) {
      assertCurrentConnection();
      return options.v0();
    }
    throw error;
  }
}
"""


V8_FIRST_PUT = """
export const v8FirstPut = <T = unknown>(
  v8Path: string,
  v0Path: string,
  v8Data?: unknown,
  v0Data: unknown = v8Data,
  config?: V8RequestConfig,
  options?: { isConfigLeaf?: boolean }
): Promise<T> => {
  const v0Config = withV0FallbackRequestConfig(config);
  return runV8WithFallback<T>({
    v8: () => apiClient.put<T>(v8Path, v8Data, withV8RequestConfig(config)),
    v0: () =>
      v0Config ? apiClient.put<T>(v0Path, v0Data, v0Config) : apiClient.put<T>(v0Path, v0Data),
    isConfigLeaf: options?.isConfigLeaf,
  });
};
"""


DIRECT_CONFIG_FILE = """
export const configFileApi = {
  async fetchConfigYaml(): Promise<string> {
    const response = await apiClient.getRaw('/config.yaml', {
      responseType: 'text',
      headers: { Accept: 'application/yaml, text/yaml, text/plain' },
    });
    return response.data;
  },
  async saveConfigYaml(content: string): Promise<void> {
    await apiClient.put('/config.yaml', content, {
      headers: { 'Content-Type': 'application/yaml' },
    });
  },
};
"""


class CPAMPTransportContractTests(unittest.TestCase):
    def _transport(self, config, helpers):
        sources = cpamp_contract._Sources({
            "apps/web/src/services/api/configFile.ts": config,
            "apps/web/src/services/api/v8Fallback.ts": helpers,
        })
        return cpamp_contract._yaml_transport(sources)

    def test_latest_fallback_wrapper_transport_is_proven(self):
        transport = self._transport(CONFIG_FILE, V8_SUPPORT + V8_FIRST_PUT)

        self.assertEqual(transport, {
            "path": "/config.yaml",
            "content_type": "application/yaml",
            "read_as_text": True,
            "preserve_document": True,
        })

    def test_direct_read_and_put_remain_supported(self):
        transport = self._transport(DIRECT_CONFIG_FILE, "")

        self.assertEqual(transport["path"], "/config.yaml")
        self.assertEqual(transport["content_type"], "application/yaml")

    def test_wrapper_name_is_discovered_from_its_definition(self):
        renamed = CONFIG_FILE.replace("v8FirstPut", "saveYamlFallbackPut")
        helpers = V8_SUPPORT + V8_FIRST_PUT.replace("v8FirstPut", "saveYamlFallbackPut")

        transport = self._transport(renamed, helpers)

        self.assertEqual(transport["path"], "/config.yaml")
        self.assertEqual(transport["content_type"], "application/yaml")

    def test_missing_local_wrapper_definition_fails_closed(self):
        with self.assertRaises(cpamp_contract.CPAMPContractError):
            self._transport(CONFIG_FILE, V8_SUPPORT)

    def test_wrapper_branches_must_use_the_same_endpoint(self):
        config = CONFIG_FILE.replace(
            "v8FirstPut('/config.yaml', '/config.yaml'",
            "v8FirstPut('/config.yaml', '/other.yaml'",
        )

        with self.assertRaises(cpamp_contract.CPAMPContractError):
            self._transport(config, V8_SUPPORT + V8_FIRST_PUT)

    def test_wrapper_branches_must_send_identical_content(self):
        config = CONFIG_FILE.replace(
            "content, content, {",
            "content, fallbackContent, {",
        )

        with self.assertRaises(cpamp_contract.CPAMPContractError):
            self._transport(config, V8_SUPPORT + V8_FIRST_PUT)

    def test_wrapper_must_supply_a_yaml_content_type_for_both_puts(self):
        config = CONFIG_FILE.replace("        'Content-Type': 'application/yaml',\n", "")

        with self.assertRaises(cpamp_contract.CPAMPContractError):
            self._transport(config, V8_SUPPORT + V8_FIRST_PUT)

    def test_transport_still_requires_a_unique_read_write_pair(self):
        config = CONFIG_FILE + """
export const otherConfigApi = {
  async saveOther(content: string): Promise<void> {
    await apiClient.put('/config.yaml', content, {
      headers: { 'Content-Type': 'application/x-yaml' },
    });
  },
};
"""

        with self.assertRaises(cpamp_contract.CPAMPContractError):
            self._transport(config, V8_SUPPORT + V8_FIRST_PUT)

    def test_yaml_editor_accepts_latest_serialized_output_and_legacy_original_return(self):
        latest = """import { parseDocument } from 'yaml';
const applyVisualChangesToYaml = (currentYaml: string): string => {
  const doc = parseDocument(currentYaml, { merge: true });
  if (doc.errors.length > 0) throw new Error('Invalid YAML');
  const output = doc.toString({ indent: 2 });
  mapVisualConfigV8Path(currentYaml);
  return output;
};
const mapVisualConfigV8Path = (path) => path;
"""
        legacy = latest.replace(
            "const output = doc.toString({ indent: 2 });",
            "if (!mapVisualConfigV8Path(currentYaml)) return currentYaml;\n  const output = doc.toString({ indent: 2 });",
        )
        for text in (latest, legacy):
            with self.subTest(latest=text is latest):
                sources = cpamp_contract._Sources({"apps/web/src/hooks/useVisualConfig.ts": text})
                path = "apps/web/src/hooks/useVisualConfig.ts"
                mapper = sources.resolve(path, "mapVisualConfigV8Path")
                cpamp_contract._yaml_editor(sources, mapper)
                self.assertIn(path, sources.used)

    def test_yaml_editor_rejects_computed_but_unreturned_serialization(self):
        text = """import { parseDocument } from 'yaml';
const applyVisualChangesToYaml = (currentYaml: string): string => {
  const doc = parseDocument(currentYaml);
  if (doc.errors.length > 0) throw new Error('Invalid YAML');
  const output = doc.toString();
  mapVisualConfigV8Path(currentYaml);
  return 'not-the-document';
};
const mapVisualConfigV8Path = (path) => path;
"""
        sources = cpamp_contract._Sources({"apps/web/src/hooks/useVisualConfig.ts": text})
        path = "apps/web/src/hooks/useVisualConfig.ts"
        mapper = sources.resolve(path, "mapVisualConfigV8Path")
        with self.assertRaises(cpamp_contract.CPAMPContractError):
            cpamp_contract._yaml_editor(sources, mapper)

    def test_serializer_wrapper_shape_is_bounded_to_base_fields_and_supported_deletes(self):
        text = """const serializeBase = (config) => {
  const payload: Record<string, unknown> = {};
  if (config.priority !== undefined) payload.priority = config.priority;
  const models = serializeModels(config.models);
  if (models) payload.models = models;
  if (config.cloak) payload.cloak = config.cloak;
  return payload;
};
const serializeCodex = (config) => {
  const payload = serializeBase(config);
  delete payload.cloak;
  return payload;
};
const serializeBad = (config) => {
  const payload = serializeBase(config);
  payload.unexpected = true;
  return payload;
};
const serializeEntry = (entry) => {
  const payload: Record<string, unknown> = {};
  if (entry.apiKey) payload['api-key'] = entry.apiKey.trim();
  return preservePersisted(entry, payload);
};
const preservePersisted = (source, target) => target;
const serializeUnknown = (entry) => {
  const payload = {};
  return unknownPersistenceHelper(entry, payload);
};
"""
        sources = cpamp_contract._Sources({"apps/web/src/services/api/providers.ts": text})
        path = "apps/web/src/services/api/providers.ts"
        codex = sources.shape(sources.resolve(path, "serializeCodex"))
        entry = sources.shape(sources.resolve(path, "serializeEntry"))
        self.assertEqual(codex["fields"], ["models", "priority"])
        self.assertEqual(entry["fields"], ["api-key"])
        self.assertIsNone(sources.shape(sources.resolve(path, "serializeBad")))
        self.assertIsNone(sources.shape(sources.resolve(path, "serializeUnknown")))

    def test_comment_apostrophes_do_not_shift_source_string_masking(self):
        text = """// Provider's setting must not shift later string quotes.
const serialize = (config) => {
  const payload = {};
  if (config.value) payload.value = config.value;
  return payload;
};
"""
        sources = cpamp_contract._Sources({"apps/web/src/services/api/providers.ts": text})
        path = "apps/web/src/services/api/providers.ts"
        self.assertIsNotNone(sources.callable(path, "serialize"))
        self.assertEqual(sources.shape(sources.resolve(path, "serialize"))["fields"], ["value"])


if __name__ == "__main__":
    unittest.main()
