import json
import unittest
from scripts.preview_gateway_headers import HEADERS, PREFIX, plan


class GatewayHeaderPreview(unittest.TestCase):
    source = 'services: {sub2api: {environment: [PRIVATE=hidden]}}'

    def test_default_blocks_unknowns(self):
        result = plan(self.source)
        self.assertNotIn('preview', result)
        self.assertEqual(len(result['blockers']), 2)
        self.assertNotIn('hidden', json.dumps(result))

    def test_only_preview_for_verified_gateway(self):
        result = plan(self.source, '{}', trusted_gateway_only=True)
        self.assertEqual(result['preview']['services']['sub2api']['environment'],
                         {PREFIX+'ADDITIONAL_ALLOWED': ','.join(HEADERS)})
        self.assertNotIn('hidden', json.dumps(result))

    def test_preserve_volume_policy(self):
        for field in ['enabled: false', 'force_remove: [X-CPA-Route-ID]',
                      'additional_allowed: [private-header]', 'additional_allowed: value',
                      'additional_allowed: ["$DYNAMIC"]', 'Enabled: false']:
            with self.subTest(field=field):
                result = plan(self.source, 'security: {response_headers: {' + field + '}}', trusted_gateway_only=True)
                self.assertTrue(result['blockers'])
                self.assertNotIn('preview', result)
                self.assertNotIn('private-header', json.dumps(result))

    def test_dynamic_environment_blocks(self):
        for value in ['env_file: other', 'environment: ["SECURITY_RESPONSE_HEADERS_ENABLED=$FLAG"]',
                      'environment: [SECURITY_RESPONSE_HEADERS_FORCE_REMOVE]',
                      'environment: {SECURITY_RESPONSE_HEADERS_ENABLED: false}']:
            result = plan('services: {sub2api: {' + value + '}}', '{}', trusted_gateway_only=True)
            self.assertNotIn('preview', result)
            self.assertTrue(result['blockers'])

    def test_idempotent(self):
        result = plan(self.source, '{}', trusted_gateway_only=True)
        again = plan(json.dumps(result['preview']), '{}', trusted_gateway_only=True)
        self.assertEqual(again['missing'], [])
        self.assertNotIn('preview', again)

    def test_duplicates_fail_closed(self):
        with self.assertRaises(ValueError):
            plan('services: {sub2api: {environment: [K=1,K=2]}}', '{}', trusted_gateway_only=True)
        with self.assertRaises(ValueError):
            plan(self.source, 'security: {}\nsecurity: {}', trusted_gateway_only=True)
