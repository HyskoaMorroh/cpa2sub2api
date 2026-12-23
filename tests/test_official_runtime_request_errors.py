import asyncio
import contextlib
import io
import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import official_cpa_runtime as runtime


class InvalidRuntimeRequestTests(unittest.IsolatedAsyncioTestCase):
    def test_upstream_timeout_keeps_long_total_streams_bounded_by_connect_and_idle_read(self):
        with patch.dict(
            "os.environ",
            {
                "CPA2SUB2API_UPSTREAM_CONNECT_TIMEOUT": "12.5",
                "CPA2SUB2API_UPSTREAM_READ_TIMEOUT": "45.25",
            },
        ):
            timeout = runtime._upstream_client_timeout()

        self.assertIsNone(timeout.total)
        self.assertEqual(timeout.connect, 12.5)
        self.assertEqual(timeout.sock_connect, 12.5)
        self.assertEqual(timeout.sock_read, 45.25)

    def test_invalid_upstream_timeout_values_use_bounded_defaults(self):
        with patch.dict(
            "os.environ",
            {
                "CPA2SUB2API_UPSTREAM_CONNECT_TIMEOUT": "NaN",
                "CPA2SUB2API_UPSTREAM_READ_TIMEOUT": "0",
            },
        ):
            timeout = runtime._upstream_client_timeout()

        self.assertIsNone(timeout.total)
        self.assertEqual(timeout.connect, 30.0)
        self.assertEqual(timeout.sock_connect, 30.0)
        self.assertEqual(timeout.sock_read, 300.0)

    async def test_upstream_stream_idle_timeout_closes_the_incomplete_response_cleanly(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        class TimedOutContent:
            async def iter_any(self):
                yield b"event: response.created\ndata: {}\n\n"
                raise asyncio.TimeoutError("fixture idle timeout")

        upstream = SimpleNamespace(
            status=200,
            headers={"Content-Type": "text/event-stream", "X-CPA-Route-ID": "b" * 40},
            content=TimedOutContent(),
        )
        app = web.Application()

        async def handle(request):
            return await runtime._stream_response(request, upstream)

        route_id = "a" * 40
        app.router.add_get(rf"/r/{route_id}/v1/responses", handle)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            response = await client.get(rf"/r/{route_id}/v1/responses")
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers.get("x-cpa-route-id"), route_id)
            body = await response.read()
            self.assertIn(b"response.created", body)
            self.assertNotIn(b"response.completed", body)
        finally:
            await client.close()

    async def test_upstream_connect_timeout_before_headers_returns_503_and_releases_the_request_lease(self):
        with tempfile.TemporaryDirectory(prefix="cpa-runtime-connect-timeout-") as state_dir:
            service = runtime.OfficialRuntime(state_dir)
            bundle = {
                "sha256": "b" * 64,
                "binding": {"cpa_base_url": "https://fixture.invalid"},
                "source_document": {"access": {"api-keys": ["fixture-client"]}},
                "control_token": "fixture-control",
                "routes": {},
            }
            service.bound_bundle = lambda: bundle

            async def ensure_consumer(_bundle):
                return None

            service._ensure_consumer = ensure_consumer

            class TimedOutClient:
                def request(self, *_args, **_kwargs):
                    raise asyncio.TimeoutError("fixture connect timeout")

            service.client = TimedOutClient()
            body = b'{"model":"gpt-5.4","input":[]}'
            request = SimpleNamespace(
                method="POST",
                headers={"Authorization": "Bearer fixture-client"},
                rel_url=SimpleNamespace(raw_path="/cpa/v1/responses", raw_query_string=""),
                read=lambda: self._read_body(body),
            )

            response = await service.forward(request)

            self.assertEqual(response.status, 503)
            self.assertEqual(service.active, 0)

    async def test_invalid_route_json_returns_400_and_releases_the_request_lease(self):
        with tempfile.TemporaryDirectory(prefix="cpa-runtime-invalid-json-") as state_dir:
            service = runtime.OfficialRuntime(state_dir)
            route_id = "a" * 40
            bundle = {
                "sha256": "b" * 64,
                "routes": {route_id: {
                    "token": "fixture-route-token",
                    "disabled": False,
                    "pin": {"header_names": []},
                    "models": ["gpt-5.4"],
                }},
            }
            service.bound_bundle = lambda: bundle

            async def ensure_consumer(_bundle):
                return None

            service._ensure_consumer = ensure_consumer
            service.consumer_generation = bundle["sha256"]
            service.consumer_pin = b"fixture-pin"
            service.consumer_routes = {route_id: "fixture-auth"}

            for body in (b"{", b"\xff"):
                with self.subTest(body=body):
                    request = SimpleNamespace(
                        method="POST",
                        headers={"Authorization": "Bearer fixture-route-token"},
                        rel_url=SimpleNamespace(
                            raw_path=f"/r/{route_id}/v1/responses",
                            raw_query_string="",
                        ),
                        read=lambda body=body: self._read_body(body),
                    )
                    response = await service.forward(request)
                    self.assertEqual(response.status, 400)
                    self.assertEqual(json.loads(response.body)["error"]["code"], "invalid_json")
                    self.assertEqual(service.active, 0)

    async def test_same_request_scope_can_retry_after_a_transient_upstream_error(self):
        with tempfile.TemporaryDirectory(prefix="cpa-runtime-transient-retry-") as state_dir:
            service = runtime.OfficialRuntime(state_dir)
            route_id = "a" * 40
            bundle = {
                "sha256": "b" * 64,
                "scope_variable_open": "{{",
                "binding": {"cpa_base_url": "https://fixture.invalid"},
                "source_document": {"access": {"api-keys": ["fixture-client"]}},
                "routes": {route_id: {
                    "token": "fixture-route-token",
                    "disabled": False,
                    "pin": {"header_names": [], "headers_sha256": "c" * 64},
                    "identity": ["codex", "https://fixture.invalid", "d" * 64],
                    "models": ["gpt-5.4"],
                    "model_mapping": {},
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
                    self.headers = {"content-type": "application/json", "X-CPA-Route-ID": "c" * 40}
                    self.body = body

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_args):
                    return None

                async def read(self):
                    return self.body

            calls = []

            class UpstreamClient:
                def request(_self, method, target, **kwargs):
                    calls.append((method, str(target), kwargs.get("data")))
                    if len(calls) == 1:
                        return UpstreamResponse(502, b"first transient response")
                    return UpstreamResponse(200, b"recovered upstream response")

            service.client = UpstreamClient()
            body = b'{"model":"gpt-5.4","input":[]}'

            async def forward_once():
                request = SimpleNamespace(
                    method="POST",
                    headers={
                        "Authorization": "Bearer fixture-route-token",
                        runtime.SCOPE_HEADER: "user/fixture-key/request-1",
                    },
                    rel_url=SimpleNamespace(
                        raw_path=f"/r/{route_id}/v1/responses",
                        raw_query_string="",
                    ),
                    read=lambda: self._read_body(body),
                )
                return await service.forward(request)

            async def stream_response(_request, upstream):
                return SimpleNamespace(status=upstream.status, body=await upstream.read())

            with patch.object(runtime, "_pin_header", return_value="fixture-signed-pin"), \
                    patch.object(runtime, "_stream_response", side_effect=stream_response):
                first = await forward_once()
                second = await forward_once()

            self.assertEqual(first.status, 502)
            self.assertEqual(first.headers.get("x-cpa-route-id"), route_id)
            self.assertEqual(second.status, 200)
            self.assertEqual(second.body, b"recovered upstream response")
            self.assertEqual(len(calls), 2)
            self.assertEqual(service.active, 0)

    async def test_concurrent_same_scope_requests_are_serialized_without_changing_route(self):
        with tempfile.TemporaryDirectory(prefix="cpa-runtime-scope-lock-") as state_dir:
            service = runtime.OfficialRuntime(state_dir)
            route_id = "a" * 40
            bundle = {
                "sha256": "b" * 64,
                "scope_variable_open": "{{",
                "binding": {"cpa_base_url": "https://fixture.invalid"},
                "source_document": {"access": {"api-keys": ["fixture-client"]}},
                "routes": {route_id: {
                    "token": "fixture-route-token",
                    "disabled": False,
                    "pin": {"header_names": [], "headers_sha256": "c" * 64},
                    "identity": ["codex", "https://fixture.invalid", "d" * 64],
                    "models": ["gpt-5.4"],
                    "model_mapping": {},
                }},
            }
            service.bound_bundle = lambda: bundle

            async def ensure_consumer(_bundle):
                return None

            service._ensure_consumer = ensure_consumer
            service.consumer_generation = bundle["sha256"]
            service.consumer_pin = b"fixture-pin"
            service.consumer_routes = {route_id: "fixture-auth"}
            first_entered = asyncio.Event()
            release_first = asyncio.Event()
            second_entered = asyncio.Event()
            release_second = asyncio.Event()
            calls = []
            active = 0
            maximum_active = 0

            class UpstreamResponse:
                def __init__(self, number):
                    self.number = number
                    self.status = 502 if number == 1 else 200
                    self.headers = {"content-type": "application/json"}
                    self.body = b"first transient response" if number == 1 else b"recovered upstream response"

                async def __aenter__(self):
                    nonlocal active, maximum_active
                    active += 1
                    maximum_active = max(maximum_active, active)
                    if self.number == 1:
                        first_entered.set()
                        await release_first.wait()
                    else:
                        second_entered.set()
                        await release_second.wait()
                    return self

                async def __aexit__(self, *_args):
                    nonlocal active
                    active -= 1
                    return None

                async def read(self):
                    return self.body

            class UpstreamClient:
                def request(_self, method, target, **kwargs):
                    calls.append((method, str(target), kwargs.get("data")))
                    return UpstreamResponse(len(calls))

            service.client = UpstreamClient()
            body = b'{"model":"gpt-5.4","input":[]}'

            async def forward_once():
                request = SimpleNamespace(
                    method="POST",
                    headers={
                        "Authorization": "Bearer fixture-route-token",
                        runtime.SCOPE_HEADER: "user/fixture-key/request-concurrent",
                    },
                    rel_url=SimpleNamespace(
                        raw_path=f"/r/{route_id}/v1/responses",
                        raw_query_string="",
                    ),
                    read=lambda: self._read_body(body),
                )
                return await service.forward(request)

            async def stream_response(_request, upstream):
                return SimpleNamespace(status=upstream.status, body=await upstream.read())

            first_task = second_task = third_task = None
            try:
                with patch.object(runtime, "_pin_header", return_value="fixture-signed-pin"), \
                        patch.object(runtime, "_stream_response", side_effect=stream_response):
                    first_task = asyncio.create_task(forward_once())
                    await asyncio.wait_for(first_entered.wait(), timeout=1)
                    second_task = asyncio.create_task(forward_once())
                    third_task = asyncio.create_task(forward_once())
                    await asyncio.sleep(0.01)
                    release_first.set()
                    await asyncio.wait_for(second_entered.wait(), timeout=1)
                    await asyncio.sleep(0.01)
                    self.assertEqual(len(calls), 2, "the next same-scope request must wait for the active request")
                    self.assertEqual(maximum_active, 1)
                    release_second.set()
                    first, second, third = await asyncio.wait_for(
                        asyncio.gather(first_task, second_task, third_task), timeout=2)
            finally:
                release_first.set()
                release_second.set()
                for task in (first_task, second_task, third_task):
                    if task is not None and not task.done():
                        task.cancel()

            self.assertEqual([first.status, second.status, third.status], [502, 200, 200])
            self.assertEqual(len(calls), 3)
            self.assertTrue(all(call[1] == calls[0][1] for call in calls))
            self.assertEqual(maximum_active, 1)
            self.assertEqual(service.pending, {})
            self.assertEqual(service.pending_refs, {})
            self.assertEqual(service.active, 0)

    async def test_streaming_only_image_limit_error_is_downscaled_to_the_reported_cap_and_retried_once(self):
        import base64
        import io
        import random

        from PIL import Image

        pixels = random.Random(7).randbytes(768 * 768 * 3)
        image = Image.frombytes("RGB", (768, 768), pixels)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        raw_image = buffer.getvalue()
        self.assertGreater(len(raw_image), 1024 * 1024)
        data_url = "data:image/png;base64," + base64.b64encode(raw_image).decode("ascii")
        payload = {"model": "gpt-5.4", "stream": True, "input": [
            {"role": "user", "content": [{"type": "input_image", "image_url": data_url}]}]}
        body = json.dumps(payload).encode("utf-8")
        message = f'model "gpt-5.4" rejects images larger than 1048576 bytes (got {len(raw_image)} bytes)'
        failed = {"type": "response.failed", "response": {"status": "failed", "error": {
            "message": message, "param": "input", "type": "invalid_request_error"}}}
        error_event = ("event: response.failed\ndata: " + json.dumps(failed) + "\n\n").encode("utf-8")
        success_chunks = [
            b'data: {"type":"response.created","response":{"status":"in_progress"}}\n\n',
            b'data: {"type":"response.output_text.delta","delta":"ok"}\n\n',
            b'data: {"type":"response.completed","response":{"status":"completed","output":[]}}\n\n',
        ]

        class FakeContent:
            def __init__(self, chunks):
                self.chunks = list(chunks)

            async def iter_any(self):
                for chunk in self.chunks:
                    yield chunk

        class UpstreamResponse:
            def __init__(self, status, chunks):
                self.status = status
                self.headers = {"content-type": "text/event-stream", "X-CPA-Route-ID": "c" * 40}
                self.content = FakeContent(chunks)
                self.chunks = chunks

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_args):
                return None

            async def read(self):
                return b"".join(self.chunks)

            def close(self):
                return None

        calls = []

        class UpstreamClient:
            def request(_self, method, target, **kwargs):
                calls.append(kwargs.get("data") or b"")
                if len(calls) == 1:
                    # Break the SSE events across arbitrary chunk boundaries.
                    first = b'data: {"type":"response.created","response":{"status":"in_progress"}}\n\n'
                    return UpstreamResponse(200, [first, error_event[:47], error_event[47:]])
                return UpstreamResponse(200, success_chunks)

        with tempfile.TemporaryDirectory(prefix="cpa-runtime-stream-image-") as state_dir:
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
                    "models": ["gpt-5.4"], "model_mapping": {},
                }},
            }
            service.bound_bundle = lambda: bundle

            async def ensure_consumer(_bundle):
                return None

            service._ensure_consumer = ensure_consumer
            service.consumer_generation = bundle["sha256"]
            service.consumer_pin = b"fixture-pin"
            service.consumer_routes = {route_id: "fixture-auth"}
            service.client = UpstreamClient()
            streamed = []

            async def fake_stream(_request, upstream, *, route_id=None, prefix=b""):
                rest = b"".join([chunk async for chunk in upstream.content.iter_any()])
                streamed.append(prefix + rest)
                return SimpleNamespace(status=upstream.status, body=prefix + rest)

            request = SimpleNamespace(
                method="POST",
                headers={"Authorization": "Bearer fixture-route-token"},
                rel_url=SimpleNamespace(raw_path=f"/r/{route_id}/v1/responses", raw_query_string=""),
                read=lambda: self._read_body(body),
            )
            with patch.object(runtime, "_pin_header", return_value="fixture-signed-pin"), \
                    patch.object(runtime, "_stream_response", side_effect=fake_stream):
                result = await service.forward(request)

            self.assertEqual(len(calls), 2, "a streaming image limit must trigger one rewritten retry")
            first = json.loads(calls[0])
            second = json.loads(calls[1])
            first_url = first["input"][0]["content"][0]["image_url"]
            second_url = second["input"][0]["content"][0]["image_url"]
            self.assertEqual(base64.b64decode(first_url.split(",", 1)[1]), raw_image)
            self.assertLessEqual(len(base64.b64decode(second_url.split(",", 1)[1])), 1048576)
            self.assertEqual(result.status, 200)
            self.assertEqual(len(streamed), 1)
            self.assertIn(b"response.completed", streamed[0])
            self.assertNotIn(b"response.failed", streamed[0])
            self.assertEqual(service.active, 0)

    async def test_normal_sse_prefix_is_forwarded_without_retry(self):
        class FakeContent:
            def __init__(self, chunks):
                self.chunks = list(chunks)

            async def iter_any(self):
                for chunk in self.chunks:
                    yield chunk

        class UpstreamResponse:
            status = 200
            headers = {"content-type": "text/event-stream"}

            def __init__(self):
                self.content = FakeContent([
                    b'data: {"type":"response.created","response":{"status":"in_progress"}}\n\n',
                    b'data: {"type":"response.output_text.delta","delta":"hello"}\n\n',
                    b'data: {"type":"response.completed","response":{"status":"completed","output":[]}}\n\n',
                ])

        upstream = UpstreamResponse()
        limit, prefix = await runtime._peek_sse_image_limit(upstream)
        self.assertIsNone(limit)
        rest = b"".join([chunk async for chunk in upstream.content.iter_any()])
        combined = prefix + rest
        self.assertIn(b"response.created", combined)
        self.assertIn(b"response.output_text.delta", combined)
        self.assertIn(b"response.completed", combined)

    @staticmethod
    async def _read_body(body):
        return body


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
            rejection = json.dumps({"error": {"message": 'level "disabled" not supported, valid levels: low, medium, high, xhigh, max', "type": "invalid_request_error", "param": "reasoning.effort", "code": "unsupported_value"}}).encode()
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
            async def stream_response(_request, upstream):
                return SimpleNamespace(status=upstream.status, body=await upstream.read())

            stderr = io.StringIO()
            with patch.object(runtime, "_pin_header", return_value="fixture-signed-pin"), \
                    patch.object(runtime, "_stream_response", side_effect=stream_response):
                with contextlib.redirect_stderr(stderr):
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
                self.assertIn("model=gpt-6.3-astra", stderr.getvalue())
                self.assertNotIn(route_id, stderr.getvalue())

    def test_unrelated_disabled_or_unsupported_error_does_not_rewrite_reasoning(self):
        body = json.dumps({"model": "gpt-6.3-astra", "reasoning": {"effort": "disabled"}}).encode()
        error = json.dumps({"error": {"message": "model is disabled and image input is not supported", "param": "input"}}).encode()
        self.assertIsNone(runtime._persistent_effort_fallback_body(body, error))

    async def test_failed_fallback_retry_does_not_cache_for_later_requests(self):
        with tempfile.TemporaryDirectory(prefix="cpa-runtime-persistent-failed-") as state_dir:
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
                    self.status, self.body = status, body
                    self.headers = {"content-type": "application/json"}
                async def __aenter__(self): return self
                async def __aexit__(self, *_args): return None
                async def read(self): return self.body

            rejection = json.dumps({"error": {"message": 'level "disabled" not supported', "param": "reasoning.effort"}}).encode()
            calls = []
            class UpstreamClient:
                def request(_self, method, target, **kwargs):
                    calls.append(json.loads(kwargs.get("data")))
                    return UpstreamResponse(400, rejection) if len(calls) % 2 else UpstreamResponse(503, b"temporary failure")
            service.client = UpstreamClient()
            body = json.dumps({"model": "gpt-6.3-astra", "input": "hi",
                               "reasoning": {"effort": "disabled", "experimental": {"persistent": {"scope": "turn"}}}}).encode()
            async def forward_once():
                request = SimpleNamespace(method="POST", headers={"Authorization": "Bearer fixture-route-token"},
                    rel_url=SimpleNamespace(raw_path=f"/r/{route_id}/v1/responses", raw_query_string=""),
                    read=lambda: self._read_body(body))
                return await service.forward(request)

            with patch.object(runtime, "_pin_header", return_value="fixture-signed-pin"):
                first = await forward_once()
                second = await forward_once()
            self.assertEqual((first.status, second.status), (503, 503))
            self.assertEqual([call["reasoning"]["effort"] for call in calls],
                             ["disabled", "max", "disabled", "max"])
            self.assertEqual(service._persistent_downgrades, set())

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
                class content:
                    @staticmethod
                    async def iter_any():
                        yield b"native persistent response"
            calls = []
            class UpstreamClient:
                def request(_self, method, target, **kwargs):
                    calls.append(json.loads(kwargs.get("data"))); return UpstreamResponse()
            service.client = UpstreamClient()
            body = json.dumps({"model": "gpt-6.3-astra", "input": "hi", "reasoning": {"effort": "disabled", "experimental": {"persistent": {"scope": "turn"}}}}).encode()
            request = SimpleNamespace(method="POST", headers={"Authorization": "Bearer fixture-route-token"},
                rel_url=SimpleNamespace(raw_path=f"/r/{route_id}/v1/responses", raw_query_string=""), read=lambda: self._read_body(body))
            async def stream_response(_request, upstream, *, route_id=None, prefix=b""):
                return SimpleNamespace(status=upstream.status, body=prefix + await upstream.read())
            with patch.object(runtime, "_pin_header", return_value="fixture-signed-pin"), \
                    patch.object(runtime, "_stream_response", side_effect=stream_response):
                response = await service.forward(request)
            self.assertEqual(response.status, 200); self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0]["reasoning"], {"effort": "disabled", "experimental": {"persistent": {"scope": "turn"}}})
            self.assertEqual(service._persistent_downgrades, set())

    @staticmethod
    async def _read_body(body):
        return body


if __name__ == "__main__":
    unittest.main()
