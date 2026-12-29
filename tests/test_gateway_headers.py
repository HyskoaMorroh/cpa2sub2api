import json
import unittest
from scripts.check_gateway_headers import inspect


class HeaderSettings(unittest.TestCase):
    def test_map(self):
        result = inspect('''services:
  sub2api:
    environment:
      SECURITY_RESPONSE_HEADERS_ENABLED: true
      SECURITY_RESPONSE_HEADERS_ADDITIONAL_ALLOWED: X-CPA-Route-ID, X-CPA-Image-Retried
      SECURITY_RESPONSE_HEADERS_FORCE_REMOVE: x-cpa-image-retried
      PRIVATE: fixture-hidden
''')
        self.assertNotIn('fixture-hidden', json.dumps(result))
        self.assertTrue(result['x-cpa-route-id']['additional_allowed'])
        self.assertFalse(result['x-cpa-route-id']['force_remove'])
        self.assertTrue(result['x-cpa-image-retried']['force_remove'])

    def test_interpolation(self):
        result = inspect('services: {sub2api: {environment: ["SECURITY_RESPONSE_HEADERS_ADDITIONAL_ALLOWED=${DYNAMIC}"]}}')
        self.assertIsNone(result['x-cpa-image-retried']['additional_allowed'])

    def test_ambiguous(self):
        for source in ('services: {sub2api: {}, sub2api: {}}', 'services: {sub2api: {environment: [A=1,A=2]}}'):
            with self.assertRaises(ValueError):
                inspect(source)
