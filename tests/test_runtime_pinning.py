import base64
import asyncio
import hashlib
import hmac
import io
import json
import os
import unittest
from types import SimpleNamespace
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

    def test_runtime_commit_pin_is_used_only_with_explicit_allow(self):
        pin = '1' * 40
        seen = {}

        def resolve(spec):
            seen[spec['repo']] = spec['ref']
            return {'commit': pin if spec['repo'] == release.CPA_REPO and spec['ref'] == pin else
                    ('4' * 40 if spec['repo'] == release.CPA_REPO else
                    ('2' * 40 if spec['repo'] == release.CPAMP_REPO else '3' * 40))}

        with patch.dict(os.environ, {'CPA_SOURCE_REF': pin, 'CPA2SUB2API_ALLOW_SOURCE_PIN': '1'}), \
                patch('dynamic_source_contract.resolve_revision', side_effect=resolve):
            refs, _ = release._current_revisions(None)
        self.assertEqual(seen[release.CPA_REPO], pin)
        self.assertEqual(refs[release.CPA_REPO], pin)

        with patch.dict(os.environ, {'CPA_SOURCE_REF': pin, 'CPA2SUB2API_ALLOW_SOURCE_PIN': ''}), \
                patch('dynamic_source_contract.resolve_revision', side_effect=resolve):
            refs, _ = release._current_revisions(None)
        self.assertEqual(seen[release.CPA_REPO], 'HEAD')
        self.assertNotEqual(refs[release.CPA_REPO], pin)

    def test_invalid_explicit_pin_fails_closed(self):
        with patch.dict(os.environ, {'CPA_SOURCE_REF': 'not-a-commit',
                                     'CPA2SUB2API_ALLOW_SOURCE_PIN': '1'}):
            with self.assertRaises(release.ContractError):
                release._pinned_source_ref('cpa')

    def test_source_watch_is_opt_out_for_config_sync_owner(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(runtime.OfficialRuntime._source_watch_enabled())
        for value in ('0', 'false', 'no', 'off'):
            with patch.dict(os.environ, {'CPA2SUB2API_OFFICIAL_RUNTIME_SOURCE_WATCH': value}):
                self.assertFalse(runtime.OfficialRuntime._source_watch_enabled())
        with patch.dict(os.environ, {'CPA2SUB2API_OFFICIAL_RUNTIME_SOURCE_WATCH': '1'}):
            self.assertTrue(runtime.OfficialRuntime._source_watch_enabled())

    def test_commit_mismatch_is_reported_before_waiting_for_active_streams(self):
        runtime_state = runtime.OfficialRuntime('.', consumer_binary='/bin/false')
        runtime_state.active = 1
        bundle = {'sha256': 'a' * 64,
                  'cpa_sources': {'router-for-me/CLIProxyAPI': '4' * 40},
                  'routes': {}}
        help_output = SimpleNamespace(stdout=b'CLIProxyAPI Version: v1.0.0, Commit: ' + b'3' * 40)
        with patch.object(runtime.subprocess, 'run', return_value=help_output):
            with self.assertRaises(runtime.OfficialRuntimeError) as raised:
                asyncio.run(runtime_state._ensure_consumer(bundle))
        self.assertEqual(str(raised.exception), 'official_cpa_binary_commit_mismatch')

    def test_drain_warning_timeout_rejects_non_finite_values(self):
        for value in ('nan', 'inf', '-inf', 'invalid'):
            with self.subTest(value=value), patch.dict(os.environ, {
                    'CPA2SUB2API_CONSUMER_DRAIN_TIMEOUT': value}):
                runtime_state = runtime.OfficialRuntime('.')
                self.assertEqual(runtime_state.consumer_drain_timeout, 15.0)
        with patch.dict(os.environ, {'CPA2SUB2API_CONSUMER_DRAIN_TIMEOUT': '0'}):
            self.assertEqual(runtime.OfficialRuntime('.').consumer_drain_timeout, 0.0)

    def test_drain_warning_never_terminates_an_active_consumer(self):
        runtime_state = runtime.OfficialRuntime('.')
        runtime_state.active = 1
        runtime_state.consumer_drain_timeout = 0
        output = io.StringIO()

        async def exercise():
            task = asyncio.create_task(runtime_state._wait_for_active_requests())
            await asyncio.sleep(0.03)
            self.assertFalse(task.done())
            self.assertEqual(runtime_state.active, 1)
            runtime_state.active = 0
            await asyncio.wait_for(task, timeout=1)

        with patch.object(runtime.sys, 'stderr', output):
            asyncio.run(exercise())
        self.assertIn('keeping the current consumer', output.getvalue())

    def test_health_reports_pending_generation_without_switching_active_consumer(self):
        runtime_state = runtime.OfficialRuntime('.', consumer_binary='/unused/cpa')
        runtime_state.active = 2
        runtime_state.consumer = SimpleNamespace(returncode=None)
        runtime_state.consumer_generation = 'a' * 64
        runtime_state.consumer_proof = {'pin_protocol': 1, 'bound_routes': 1}
        runtime_state.bound_bundle = lambda: {'sha256': 'b' * 64}

        async def unexpected_switch(_bundle):
            raise AssertionError('health must not wait for or switch an active consumer')

        runtime_state._ensure_consumer = unexpected_switch
        response = asyncio.run(runtime_state.health(None))
        value = json.loads(response.text)
        self.assertEqual(response.status, 200)
        self.assertEqual(value['status'], 'draining')
        self.assertEqual(value['active_requests'], 2)
        self.assertEqual(value['generation'], 'a' * 64)
        self.assertEqual(value['pending_generation'], 'b' * 64)

    def test_health_exposes_binary_pin_while_activation_lock_is_held(self):
        """A draining/starting runtime must not hide the binary pin from config-sync."""
        runtime_state = runtime.OfficialRuntime('.', consumer_binary='/unused/cpa')
        runtime_state.binary_commit = 'c' * 40
        runtime_state.expected_commit = 'e' * 40
        runtime_state.consumer_proof = {'commit': 'c' * 40, 'version': 'v8.1.38'}
        runtime_state.bound_bundle = lambda: {'sha256': 'b' * 64, 'source_sha256': 'd' * 64}

        async def unexpected_switch(_bundle):
            raise AssertionError('health must not queue behind an in-flight activation')

        runtime_state._ensure_consumer = unexpected_switch

        async def exercise():
            await runtime_state.activate_lock.acquire()
            try:
                response = await runtime_state.health(None)
            finally:
                runtime_state.activate_lock.release()
            return response

        response = asyncio.run(exercise())
        value = json.loads(response.text)
        self.assertEqual(response.status, 503)
        self.assertEqual(value['status'], 'starting')
        self.assertEqual(value['binary_commit'], 'c' * 40)
        self.assertEqual(value['expected_commit'], 'e' * 40)
        self.assertEqual(value['consumer']['commit'], 'c' * 40)
        self.assertEqual(value['pending_generation'], 'b' * 64)

    def test_health_still_waits_for_quick_check_when_consumer_already_matches(self):
        runtime_state = runtime.OfficialRuntime('.', consumer_binary='/unused/cpa')
        runtime_state.binary_commit = 'c' * 40
        runtime_state.consumer = SimpleNamespace(returncode=None)
        runtime_state.consumer_generation = 'a' * 64
        runtime_state.consumer_proof = {'commit': 'c' * 40}
        runtime_state.bound_bundle = lambda: {'sha256': 'a' * 64, 'source_sha256': 'd' * 64}
        calls = []

        async def ensure(bundle):
            calls.append(bundle['sha256'])

        runtime_state._ensure_consumer = ensure

        async def exercise():
            await runtime_state.activate_lock.acquire()
            try:
                return await runtime_state.health(None)
            finally:
                runtime_state.activate_lock.release()

        response = asyncio.run(exercise())
        value = json.loads(response.text)
        self.assertEqual(response.status, 200)
        self.assertEqual(value['status'], 'ready')
        self.assertEqual(calls, ['a' * 64])
