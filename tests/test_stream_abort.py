import unittest

import aiohttp
from aiohttp import web

import official_cpa_runtime as runtime


class StreamAbortRegressionTests(unittest.IsolatedAsyncioTestCase):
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


if __name__ == "__main__":
    unittest.main()
