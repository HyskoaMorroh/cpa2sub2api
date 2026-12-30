import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import official_cpa_runtime as runtime


class PersistentEffortCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejected_gpt63_persistent_is_retried_at_max_then_cached_for_that_route_only(self):
        with tempfile.TemporaryDirectory(prefix="cpa-runtime-persistent-") as state_dir:
            service = runtime.OfficialRuntime(state_dir)
            route_id = "a" * 40
            bundle = {
                "sha256": "b" * 64,
                "binding": {"cpa_base_url": "https://fixture.invalid"},
                "source_document": {"access": {"api-keys": []}},
                "routes": {route_id: {
                    "token": "fixture-route-token", "disabled": False,
                    "pin": {"header_names": [], "headers_sha256": "c" * 64},
                    "identity": ["codex", "https://fixture.invalid", "d" * 64],
                    "models": ["gpt-6.3-astra"], "model_mapping": {},
                }},
            }
            service.bound_bundle = lambda: bundle
            async def ensure_consumer(_bundle):
                return None
            service._ensure_consumer = ensure_consumer
            service.consumer_generation = bundle["sha256"]
            service.consumer_pin = b"fixture-pin"
            service.consumer_routes = {route_id: "fixture-auth"}

            class UpstreamResponse:
                def __init__(self, status, body):
                    self.status = status
                    self.body = body
                    self.headers = {"content-type": "application/json"}
                async def __aenter__(self):
                    return self
                async def __aexit__(self, *_args):
                    return None
                async def read(self):
                    return self.body

            calls = []
            rejection = json.dumps({"error": {"message": 'level "disabled" not supported, valid levels: low, medium, high, xhigh, max', "type": "invalid_request_error"}}).encode()
            class UpstreamClient:
                def request(_self, method, target, **kwargs):
                    calls.append(json.loads(kwargs.get("data")))
                    return UpstreamResponse(400, rejection) if len(calls) == 1 else UpstreamResponse(200, b"recovered persistent-compatible response")

            service.client = UpstreamClient()
            body = json.dumps({"model": "gpt-6.3-astra", "input": "hi", "reasoning": {"effort": "disabled", "experimental": {"persistent": {"scope": "turn"}}}}).encode()
            async def forward_once():
                request = SimpleNamespace(
                    method="POST", headers={"Authorization": "Bearer fixture-route-token"},
                    rel_url=SimpleNamespace(raw_path=f"/r/{route_id}/v1/responses", raw_query_string=""),
                    read=lambda: self._read_body(body),
                )
                return await service.forward(request)
            async def stream_response(_request, upstream, *, on_success=None, **_kwargs):
                result = SimpleNamespace(status=upstream.status, body=await upstream.read())
                if on_success:
                    on_success()
                return result

            with patch.object(runtime, "_pin_header", return_value="fixture-signed-pin"), \
                    patch.object(runtime, "_stream_response", side_effect=stream_response):
                first = await forward_once()
                self.assertEqual(first.status, 200)
                self.assertEqual(len(calls), 2)
                self.assertEqual(calls[0]["reasoning"]["effort"], "disabled")
                self.assertIn("experimental", calls[0]["reasoning"])
                self.assertEqual(calls[1]["reasoning"]["effort"], "max")
                self.assertNotIn("experimental", calls[1]["reasoning"])
                self.assertEqual(service.active, 0)
                # A later request on the same route/model is downgraded before sending (no extra 400 attempt).
                again = await forward_once()
                self.assertEqual(again.status, 200)
                self.assertEqual(len(calls), 3)
                self.assertEqual(calls[2]["reasoning"]["effort"], "max")

    async def test_compatible_upstream_receives_persistent_unchanged(self):
        with tempfile.TemporaryDirectory(prefix="cpa-runtime-persistent-ok-") as state_dir:
            service = runtime.OfficialRuntime(state_dir)
            route_id = "a" * 40
            bundle = {"sha256": "b" * 64, "binding": {"cpa_base_url": "https://fixture.invalid"},
                      "source_document": {"access": {"api-keys": []}},
                      "routes": {route_id: {"token": "fixture-route-token", "disabled": False,
                          "pin": {"header_names": [], "headers_sha256": "c" * 64},
                          "identity": ["codex", "https://fixture.invalid", "d" * 64],
                          "models": ["gpt-6.3-astra"], "model_mapping": {}}}}
            service.bound_bundle = lambda: bundle
            async def ensure_consumer(_bundle):
                return None
            service._ensure_consumer = ensure_consumer
            service.consumer_generation = bundle["sha256"]; service.consumer_pin = b"fixture-pin"; service.consumer_routes = {route_id: "fixture-auth"}
            class UpstreamResponse:
                status = 200; headers = {"content-type": "text/event-stream"}; body = b"native persistent response"
                async def __aenter__(self): return self
                async def __aexit__(self, *_args): return None
                async def read(self): return self.body
            calls = []
            class UpstreamClient:
                def request(_self, method, target, **kwargs):
                    calls.append(json.loads(kwargs.get("data"))); return UpstreamResponse()
            service.client = UpstreamClient()
            body = json.dumps({"model": "gpt-6.3-astra", "input": "hi", "reasoning": {"effort": "disabled", "experimental": {"persistent": {"scope": "turn"}}}}).encode()
            request = SimpleNamespace(method="POST", headers={"Authorization": "Bearer fixture-route-token"},
                rel_url=SimpleNamespace(raw_path=f"/r/{route_id}/v1/responses", raw_query_string=""), read=lambda: self._read_body(body))
            async def stream_response(_request, upstream): return SimpleNamespace(status=upstream.status, body=await upstream.read())
            with patch.object(runtime, "_pin_header", return_value="fixture-signed-pin"), \
                    patch.object(runtime, "_stream_response", side_effect=stream_response):
                response = await service.forward(request)
            self.assertEqual(response.status, 200); self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["reasoning"], {"effort": "disabled", "experimental": {"persistent": {"scope": "turn"}}})
            self.assertEqual(service._persistent_downgrades, set())

    @staticmethod
    async def _read_body(body):
        return body

