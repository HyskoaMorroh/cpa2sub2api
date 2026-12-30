import unittest

import aiohttp
from aiohttp import web
from types import SimpleNamespace
from unittest.mock import patch

import official_cpa_runtime as runtime


class StreamAbortRegressionTests(unittest.IsolatedAsyncioTestCase):
    def test_sse_event_parts_preserves_multiline_compatibility(self):
        raw = b'event: response.failed\r\ndata:  first\r\ndata: second\xff\r\n\r\n'
        self.assertEqual(runtime._sse_event_parts(raw),
                         ('response.failed', 'first\nsecond\ufffd'.encode('utf-8'), raw.decode('utf-8', 'replace')))
        self.assertEqual(runtime._sse_event_parts(b': ping\n'), ('', b'', ': ping\n'))

    async def _serve(self, app):
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.addAsyncCleanup(runner.cleanup)
        return "http://127.0.0.1:%d" % runner.addresses[0][1]

    async def _proxy_case(self, payload, content_type, abort):
        upstream_app = web.Application()

        async def upstream(request):
            response = web.StreamResponse(status=200, headers={"Content-Type": content_type})
            await response.prepare(request)
            await response.write(payload)
            if abort:
                request.transport.abort()
                return response
            await response.write_eof()
            return response

        upstream_app.router.add_get("/", upstream)
        upstream_origin = await self._serve(upstream_app)
        upstream_client = aiohttp.ClientSession(trust_env=False)
        self.addAsyncCleanup(upstream_client.close)

        proxy_app = web.Application()

        async def proxy(request):
            upstream_response = await upstream_client.get(upstream_origin + "/")
            try:
                return await runtime._stream_response(request, upstream_response)
            finally:
                upstream_response.close()

        proxy_app.router.add_get("/", proxy)
        proxy_origin = await self._serve(proxy_app)
        client = aiohttp.ClientSession(trust_env=False)
        self.addAsyncCleanup(client.close)
        return client, proxy_origin + "/"

    async def test_upstream_abort_closes_downstream_json_without_normal_eof(self):
        client, url = await self._proxy_case(b'{"partial":', "application/json", True)
        with self.assertRaises(aiohttp.ClientPayloadError):
            async with client.get(url) as response:
                self.assertEqual(response.status, 200)
                await response.read()

    async def test_upstream_abort_closes_downstream_sse_without_completion(self):
        client, url = await self._proxy_case(
            b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n',
            "text/event-stream", True)
        with self.assertRaises(aiohttp.ClientPayloadError):
            async with client.get(url) as response:
                self.assertEqual(response.status, 200)
                body = await response.read()
                self.assertNotIn(b"response.completed", body)

    async def test_normal_stream_still_ends_with_eof(self):
        client, url = await self._proxy_case(b'{"ok":true}', "application/json", False)
        async with client.get(url) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(await response.read(), b'{"ok":true}')

    async def test_downstream_disconnect_during_eof_is_incomplete_and_not_success(self):
        class DownstreamTransport:
            closed = False

            def close(self):
                self.closed = True

        class BrokenResponse:
            def __init__(self, *, status, headers):
                self.status = status
                self.headers = headers
                self.forced = False

            async def prepare(self, request):
                return None

            async def write(self, chunk):
                return None

            async def write_eof(self):
                raise ConnectionResetError("downstream closed before EOF")

            def force_close(self):
                self.forced = True

        class Content:
            async def iter_any(self):
                yield b'{"ok":true}'

        upstream = SimpleNamespace(status=200, headers={}, content=Content())
        transport = DownstreamTransport()
        request = SimpleNamespace(rel_url=SimpleNamespace(raw_path="/"), transport=transport)
        completed = []

        with patch("aiohttp.web.StreamResponse", BrokenResponse):
            result = await runtime._stream_response(request, upstream, on_success=lambda: completed.append(True))

        self.assertIsInstance(result, BrokenResponse)
        self.assertTrue(result.forced)
        self.assertTrue(transport.closed)
        self.assertEqual(completed, [])


if __name__ == "__main__":
    unittest.main()
