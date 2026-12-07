import base64
import hashlib
import hmac
import json
import unittest
from unittest.mock import patch

import build_sub2api_release as release
import official_cpa_runtime as runtime


class RuntimePinningTests(unittest.TestCase):
    def setUp(self):
        self.credential = hashlib.sha256(b'example-key').hexdigest()
        self.headers = runtime._header_snapshot({'X-Tenant': 'tenant-a'})
        self.endpoint = 'http://127.0.0.1:12345/v1'
        self.section = 'codex-api-key'
        self.route_id = '3' * 40
        self.bundle = {'sha256': 'a' * 64, 'source_sha256': 'b' * 64, 'routes': {
            self.route_id: {'disabled': False, 'pin': self.headers,
                            'identity': list(release._identity(self.section, self.endpoint, self.credential))},
        }}
        self.registry = {'generation': self.bundle['sha256'], 'source_sha256': self.bundle['source_sha256'],
                         'entries': [{'section': self.section, 'base_url': self.endpoint,
                                      'credential_sha256': self.credential, 'auth_id': 'example-cpa-id',
                                      'headers_sha256': self.headers['headers_sha256']}]}

    def test_signed_binding_contains_generation_route_credential_headers_and_target(self):
        key = b'example-key-only-for-test'.ljust(32, b'0')
        with patch.object(runtime.time, 'time', return_value=1000):
            token = runtime._pin_header(key, self.bundle, self.route_id, 'example-cpa-id', self.credential,
                                        self.headers['headers_sha256'], 'GET', '/v1/responses?x=%2F')
        payload, signature = token.split('.')
        decode = lambda part: base64.urlsafe_b64decode(part + '=' * (-len(part) % 4))
        self.assertEqual(decode(signature), hmac.digest(key, b'cpa2sub2api-pin-v1.' + payload.encode(), 'sha256'))
        claim = json.loads(decode(payload))
        self.assertRegex(claim.pop('nonce'), '^[0-9a-f]{32}$')
        self.assertEqual(claim, {'v': 1, 'generation': 'a' * 64, 'source_sha256': 'b' * 64,
                                 'route_id': self.route_id, 'auth_id': 'example-cpa-id', 'ts': 1000,
                                 'credential_sha256': self.credential, 'headers_sha256': self.headers['headers_sha256'],
                                 'method': 'GET', 'request_uri': '/v1/responses?x=%2F'})

    def test_registry_requires_unique_credential_and_header_snapshot(self):
        self.assertEqual(runtime._pin_routes(self.bundle, self.registry), {self.route_id: 'example-cpa-id'})
        original = self.registry['entries'][0]
        for entries in ([dict(original, headers_sha256='c' * 64)], [original, dict(original, auth_id='other')], []):
            with self.subTest(registered=len(entries)), self.assertRaises(runtime.RoutePinError):
                runtime._pin_routes(self.bundle, dict(self.registry, entries=entries))

    def test_client_supplied_internal_auth_headers_are_removed(self):
        headers = {'Authorization': 'Bearer fixture', 'X-Goog-API-Key': 'fixture',
                   'X-CPA2Sub2API-Pin': 'fixture', 'Content-Type': 'application/json'}
        self.assertEqual(runtime._headers(headers, request=True), [('Content-Type', 'application/json')])
