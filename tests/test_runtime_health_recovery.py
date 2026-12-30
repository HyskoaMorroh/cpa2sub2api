"""Health must expose enough state for the updater to repair a degraded runtime."""
import asyncio
import json
import unittest

import official_cpa_runtime as runtime


class RuntimeHealthRecoveryTests(unittest.TestCase):
    def _state(self, active):
        state = runtime.OfficialRuntime('.', consumer_binary='/unused/cpa')
        state.active = active
        state.consumer_proof = {'commit': 'c' * 40, 'pin_protocol': 1, 'bound_routes': 1}
        return state

    def test_degraded_health_exposes_active_request_count(self):
        state = self._state(0)

        def unavailable():
            raise runtime.OfficialRuntimeError('official_cpa_source_binding_mismatch')

        state.bound_bundle = unavailable
        state._stale_bundle = lambda _error: {'sha256': 'a' * 64, 'source_sha256': 'b' * 64}

        async def no_switch(_bundle):
            return None

        state._ensure_consumer = no_switch
        response = asyncio.run(state.health(None))
        value = json.loads(response.text)
        self.assertEqual(response.status, 200)
        self.assertEqual(value['status'], 'degraded')
        self.assertEqual(value['active_requests'], 0)
        self.assertIs(value['official_cpa'], True)

    def test_unavailable_health_exposes_active_request_count(self):
        state = self._state(1)

        def unavailable():
            raise runtime.OfficialRuntimeError('official_cpa_source_binding_mismatch')

        def stale(_error):
            raise runtime.OfficialRuntimeError('official_cpa_source_binding_mismatch')

        state.bound_bundle = unavailable
        state._stale_bundle = stale
        response = asyncio.run(state.health(None))
        value = json.loads(response.text)
        self.assertEqual(response.status, 503)
        self.assertEqual(value['status'], 'unavailable')
        self.assertEqual(value['active_requests'], 1)
        self.assertIs(value['official_cpa'], True)


if __name__ == '__main__':
    unittest.main()
