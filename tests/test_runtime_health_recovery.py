"""Health must expose enough state for the updater to repair a degraded runtime."""
import asyncio
import json
import os
import unittest

import official_cpa_runtime as runtime


class RuntimeHealthRecoveryTests(unittest.TestCase):
    def _state(self, active):
        state = runtime.OfficialRuntime('.', consumer_binary='/unused/cpa')
        state.active = active
        state.consumer_proof = {'commit': 'c' * 40, 'pin_protocol': 1, 'bound_routes': 1}
        return state

    def test_waiting_for_activation_is_busy_but_does_not_block_drain(self):
        from types import SimpleNamespace
        from yarl import URL

        async def exercise():
            state = self._state(0)
            state.bound_bundle = lambda: {'sha256': 'a' * 64, 'source_sha256': 'b' * 64,
                                          'source_document': {}, 'control_token': 'test'}
            entered = asyncio.Event()
            hold = asyncio.Event()

            async def activate(_bundle):
                async with state.activate_lock:
                    entered.set()
                    await hold.wait()

            state._ensure_consumer = activate
            request = SimpleNamespace(rel_url=URL('/cpa/v1/responses'), headers={'Authorization': 'Bearer test'})
            tasks = [asyncio.create_task(state.forward(request)) for _ in range(2)]
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertEqual(state.active, 0)
                reply = json.loads((await asyncio.wait_for(state.health(None), 2)).text)
                self.assertEqual(reply['status'], 'starting')
                self.assertEqual(reply['active_requests'], 2)
                self.assertEqual(reply['waiting_requests'], 2)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            self.assertEqual(state.waiting_requests, 0)
            self.assertEqual(state.active, 0)

        asyncio.run(exercise())

    @unittest.skipIf(os.name == 'nt', 'requires POSIX advisory file locks')
    def test_drain_intent_blocks_new_leases_and_health_reports_starting(self):
        import fcntl
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            admission = Path(folder) / 'release-admission.lock'
            drain = Path(folder) / 'release-drain.lock'
            admission.write_text('', encoding='utf-8')
            drain.write_text('', encoding='utf-8')
            state = self._state(0)
            state.cutover_path = admission
            state.drain_path = drain
            descriptor = os.open(drain, os.O_RDONLY)
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                with self.assertRaises(BlockingIOError):
                    state._take_cutover_lease()
                response = asyncio.run(state.health(None))
                payload = json.loads(response.text)
                self.assertEqual(response.status, 503)
                self.assertEqual(payload['status'], 'starting')
                self.assertEqual(payload['active_requests'], 0)
                self.assertIs(payload['official_cpa'], True)
            finally:
                os.close(descriptor)
            lease = state._take_cutover_lease()
            self.assertIsNotNone(lease)
            if lease is not None:
                os.close(lease)

    @unittest.skipIf(os.name == 'nt', 'requires POSIX advisory file locks')
    def test_drain_probe_stays_held_until_admission_lease_is_acquired(self):
        import fcntl
        import tempfile
        import threading
        from pathlib import Path
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as folder:
            admission = Path(folder) / 'release-admission.lock'
            drain = Path(folder) / 'release-drain.lock'
            admission.write_text('', encoding='utf-8')
            drain.write_text('', encoding='utf-8')
            state = self._state(0)
            state.cutover_path = admission
            state.drain_path = drain
            admission_opened = threading.Event()
            continue_runtime = threading.Event()
            original_open = os.open
            leases = []
            errors = []

            def pause_before_admission(path, *args, **kwargs):
                if os.fspath(path) == str(admission):
                    admission_opened.set()
                    if not continue_runtime.wait(2):
                        raise TimeoutError('runtime admission handoff was not released')
                return original_open(path, *args, **kwargs)

            def take_lease():
                try:
                    leases.append(state._take_cutover_lease())
                except BaseException as exc:
                    errors.append(exc)

            updater_drain = original_open(drain, os.O_RDONLY)
            try:
                with patch.object(runtime.os, 'open', side_effect=pause_before_admission):
                    worker = threading.Thread(target=take_lease)
                    worker.start()
                    self.assertTrue(admission_opened.wait(2))
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(updater_drain, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    continue_runtime.set()
                    worker.join(2)
                    self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(len(leases), 1)
                fcntl.flock(updater_drain, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                continue_runtime.set()
                if leases and leases[0] is not None:
                    os.close(leases[0])
                os.close(updater_drain)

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
