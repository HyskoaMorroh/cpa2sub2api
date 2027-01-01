import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import runpy
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import build_sub2api_release as release
import official_cpa_runtime as runtime
try:
    from .test_image_normalize import sample_png
    from .test_release_acceptance import CONTRACT
except ImportError:  # Keep direct file execution working for focused debugging.
    from test_image_normalize import sample_png
    from test_release_acceptance import CONTRACT


def unused_port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


MODEL = "gpt-5.4"
SOURCE_COMMIT = os.environ.get("CPA2SUB2API_TEST_CPA_COMMIT")
CPA_BINARY = os.environ.get("CPA2SUB2API_TEST_CPA_BINARY")


@unittest.skipUnless(CPA_BINARY, "set CPA2SUB2API_TEST_CPA_BINARY to the locally built adapter")
class OfficialCPALoopbackTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        marker = b"/__cpa2sub2api/registry"
        overlap = b""
        found_adapter = False
        with open(CPA_BINARY, "rb") as binary:
            while chunk := binary.read(1024 * 1024):
                window = overlap + chunk
                if marker in window:
                    found_adapter = True
                    break
                overlap = window[-len(marker) + 1:]
        if not found_adapter:
            raise RuntimeError("loopback tests require a CLIProxyAPI binary rebuilt with third_party/cpa_pin/apply.py")
        version = subprocess.run(
            [CPA_BINARY, "-h"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=15, check=True,
        ).stdout
        match = re.search(r"\bCommit:\s*([0-9a-f]{40})\b", version, re.IGNORECASE)
        if not match:
            raise RuntimeError("locally built CLIProxyAPI adapter did not report a verifiable source commit")
        cls.source_commit = match.group(1).lower()
        if SOURCE_COMMIT and cls.source_commit != SOURCE_COMMIT:
            raise RuntimeError("loopback binary does not match the tested source commit")

    async def serve(self, app, port=0):
        from aiohttp import web

        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", port)
        await site.start()
        return "http://127.0.0.1:%d" % runner.addresses[0][1]

    async def upstream(self, label):
        from aiohttp import WSMsgType, web

        def capture(request, transport, body):
            self.upstream_calls.append((label, transport, request.headers.get("Authorization"),
                request.headers.get("X-Fixture-Tenant"), request.headers.get(runtime.PIN_HEADER), body["model"]))
            return {"type": "response.completed", "sequence_number": 1, "response": {
                "id": "resp-" + label, "object": "response", "model": MODEL, "status": "completed", "output": [],
                "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
            }}

        async def http(request):
            body = await request.json()
            event = capture(request, "http", body)
            if self.image_limit is not None:
                images = [base64.b64decode(item["image_url"].split(",", 1)[1]) for item in body["input"][0]["content"]]
                self.image_attempts.append(images)
                oversized = [len(raw) for raw in images if len(raw) > self.image_limit]
                if oversized and getattr(self, "image_limit_sse", False):
                    message = (f'model "{MODEL}" rejects images larger than {self.image_limit} bytes '
                               f'(got {max(oversized)} bytes)')
                    failed = {"type": "response.failed", "response": {"status": "failed", "error": {
                        "message": message, "param": "input", "type": "invalid_request_error"}}}
                    return web.Response(text="event: response.failed\ndata: " + json.dumps(failed) + "\n\n",
                                        content_type="text/event-stream")
                if any(len(raw) > self.image_limit for raw in images):
                    return web.json_response({"error": {"message": f"Image file is larger than {self.image_limit} bytes",
                                                        "type": "invalid_request_error", "code": "image_too_large"}}, status=413)
            if self.image_error_message is not None:
                return web.json_response({"error": {"message": self.image_error_message,
                                                    "type": "invalid_request_error", "code": "image_rejected"}}, status=413)
            if self.finish_retry_stream is None:
                return web.Response(text="data: " + json.dumps(event) + "\n\n", content_type="text/event-stream")

            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            delta = {"type": "response.output_text.delta", "sequence_number": 0,
                     "item_id": "fixture-message", "output_index": 0, "content_index": 0, "delta": "streamed"}
            await stream.write(("data: " + json.dumps(delta) + "\n\n").encode())
            await asyncio.wait_for(self.finish_retry_stream.wait(), timeout=8)
            await stream.write(("data: " + json.dumps(event) + "\n\n").encode())
            await stream.write_eof()
            return stream

        async def websocket(request):
            ws = web.WebSocketResponse(compress=False)
            await ws.prepare(request)
            async for message in ws:
                if message.type == WSMsgType.TEXT:
                    await ws.send_json(capture(request, "ws", message.json()))
            return ws

        app = web.Application(client_max_size=4 * 1024 * 1024)
        app.router.add_post("/v1/responses", http)
        app.router.add_get("/v1/responses", websocket)
        return await self.serve(app) + "/v1"

    async def asyncSetUp(self):
        import aiohttp
        import yaml

        self.upstream_calls = []
        self.image_limit = None
        self.image_limit_sse = False
        self.image_error_message = None
        self.image_attempts = []
        self.finish_retry_stream = None
        upstreams = {label: await self.upstream(label) for label in ("a", "b")}
        temp = tempfile.TemporaryDirectory(prefix="cpa-loopback-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.root = root
        self.source = root / "fixture.yaml"
        self.source.write_text(yaml.safe_dump({
            "config-version": 8,
            "server": {"host": "127.0.0.1", "port": unused_port()},
            "management": {"disable-control-panel": True},
            "oauth": {"auth-dir": str(root / "source-auth")},
            "access": {"api-keys": ["fixture-cpa-client"]},
            "api-keys": {"codex": [{"name": "fixture-" + label,
                "base-url": endpoint, "proxy-url": "direct", "priority": 2,
                "headers": {"X-Fixture-Tenant": "tenant-" + label},
                "keys": [{"api-key": "fixture-" + label, "websockets": True}],
                "models": [{"name": MODEL}],
            } for label, endpoint in upstreams.items()]},
        }), encoding="utf-8")
        self.state = root / "state"
        self.cpa = "http://127.0.0.1:%d" % unused_port()
        port = unused_port()
        self.origin = "http://127.0.0.1:%d" % port
        self.bundle = {}
        refs = dict(CONTRACT.get("refs", {}))
        refs[release.CPA_REPO] = self.source_commit
        self.contract = dict(CONTRACT, refs=refs)
        with patch.dict(os.environ, {"CPA2SUB2API_OFFICIAL_RUNTIME": "official",
                    "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL": self.origin,
                    "CPA2SUB2API_OFFICIAL_CPA_BASE_URL": self.cpa}):
            release.direct_plan(str(self.source), self.contract, runtime_bundle=self.bundle)
        runtime.export_bundle(self.bundle, self.state)
        self.engine = runtime.OfficialRuntime(self.state, self.source, CPA_BINARY, root)
        await self.serve(runtime.create_app(self.engine), port)
        self.client = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40), trust_env=False)
        self.addAsyncCleanup(self.client.close)
        self.routes = {label: next(route_id for route_id, route in self.bundle["routes"].items()
                                  if route["identity"][1] == endpoint) for label, endpoint in upstreams.items()}
        dead_proxy = "http://127.0.0.1:%d" % unused_port()
        with patch.dict(os.environ, {"HTTP_PROXY": dead_proxy, "HTTPS_PROXY": dead_proxy,
                    "ALL_PROXY": dead_proxy, "NO_PROXY": "127.0.0.1,localhost,::1"}):
            async with self.client.get(self.origin + "/health") as response:
                proof = await response.json()
                self.assertEqual(response.status, 200, proof.get("error"))
        self.assertEqual(proof["status"], "ready")
        self.assertEqual(proof["generation"], self.bundle["sha256"])
        self.assertEqual(proof["consumer"]["commit"], self.source_commit)
        self.assertEqual(proof["expected_commit"], self.source_commit)
        self.assertEqual(proof["binary_commit"], self.source_commit)
        if os.environ.get("CPA2SUB2API_TEST_CPA_COMMIT"):
            self.assertEqual(self.source_commit, os.environ["CPA2SUB2API_TEST_CPA_COMMIT"])
        self.assertEqual(proof["consumer"]["bound_routes"], 2)
        self.assertFalse((root / "source-auth").exists())

    def scoped(self, label):
        route_id = self.routes[label]
        return self.origin + "/r/" + route_id + "/v1/responses", {
            "Authorization": "Bearer " + self.bundle["routes"][route_id]["token"],
            "X-Fixture-Tenant": "incoming-fixture-tenant",
            runtime.PIN_HEADER: "incoming-fixture-pin",
        }

    def binding(self, label="a", **changes):
        route_id = self.routes[label]
        route = self.bundle["routes"][route_id]
        data = {"bundle": self.bundle, "route_id": route_id, "auth_id": self.engine.consumer_routes[route_id],
                "credential_sha": route["identity"][2], "headers_sha": route["pin"]["headers_sha256"],
                "method": "POST", "request_uri": "/v1/responses"}
        data.update(changes)
        return runtime._pin_header(self.engine.consumer_pin, **data)

    async def test_same_model_exact_credentials_across_json_sse_and_websocket(self):
        import aiohttp

        for label in self.routes:
            endpoint, headers = self.scoped(label)
            async with self.client.post(endpoint, json={"model": MODEL, "input": []}, headers=headers) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual((await response.json())["id"], "resp-" + label)
            async with self.client.post(endpoint, json={"model": MODEL, "input": [], "stream": True},
                                        headers=headers) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.content_type, "text/event-stream")
                event = await response.content.readline()
                self.assertIn(b"response.completed", event)
                self.assertIn(("resp-" + label).encode(), event)
                await response.read()
            async with self.client.ws_connect(endpoint, headers=headers,
                                               timeout=aiohttp.ClientWSTimeout(ws_receive=5)) as ws:
                await ws.send_json({"type": "response.create", "model": MODEL, "input": []})
                event = await ws.receive_json()
                self.assertEqual(event["type"], "response.completed", event.get("error"))
                self.assertEqual(event["response"]["id"], "resp-" + label)
        self.assertEqual(self.upstream_calls, [
            (label, transport, "Bearer fixture-" + label, "tenant-" + label, None, MODEL)
            for label in self.routes for transport in ("http", "http", "ws")
        ])

    async def test_oversized_image_retry_resigns_without_changing_small_image(self):
        self.image_limit = 16384
        large, small = sample_png(128), sample_png(68)
        self.assertGreater(len(large), self.image_limit)
        self.assertGreater(len(small), self.image_limit - 4096)
        self.assertLess(len(small), self.image_limit)
        content = [{"type": "input_image", "image_url": "data:image/png;base64," + base64.b64encode(raw).decode("ascii")}
                   for raw in (large, small)]
        payload = {"model": MODEL, "stream": True, "input": [{"role": "user", "content": content}]}
        endpoint, headers = self.scoped("a")
        async with self.client.post(endpoint, json=payload, headers=headers) as result:
            self.assertEqual(result.status, 200)
            self.assertEqual(result.content_type, "text/event-stream")
            self.assertIn(b"response.completed", await result.read())
        self.assertEqual(len(self.image_attempts), 2)
        self.assertEqual(self.image_attempts[0], [large, small])
        self.assertLessEqual(len(self.image_attempts[1][0]), self.image_limit)
        self.assertEqual(self.image_attempts[1][1], small)
        self.assertEqual([call[0] for call in self.upstream_calls], ["a", "a"])

    async def test_streaming_only_image_limit_error_is_downscaled_and_retried(self):
        # Regression for the live 1.4 MiB custom_tool_call_output image that was
        # rejected by a streaming 200 response.failed (no HTTP 400 to react to).
        self.image_limit = 1024 * 1024
        self.image_limit_sse = True
        raw = sample_png(768)
        self.assertGreater(len(raw), self.image_limit)
        content = [{"type": "input_image",
                    "image_url": "data:image/png;base64," + base64.b64encode(raw).decode("ascii")}]
        payload = {"model": MODEL, "stream": True, "input": [{"role": "user", "content": content}]}
        endpoint, headers = self.scoped("a")
        async with self.client.post(endpoint, json=payload, headers=headers) as result:
            self.assertEqual(result.status, 200)
            self.assertEqual(result.content_type, "text/event-stream")
            text = (await result.read()).decode("utf-8", "replace")
        self.assertNotIn("response.failed", text)
        self.assertIn("response.completed", text)
        self.assertEqual(len(self.image_attempts), 2, "the streaming image error must be compressed and retried once")
        self.assertGreater(len(self.image_attempts[0][0]), self.image_limit)
        self.assertLessEqual(len(self.image_attempts[1][0]), self.image_limit)

    async def test_negated_image_limit_does_not_trigger_lossy_retry(self):
        self.image_error_message = "no limit for image size, got 4 MB"
        source = "data:image/png;base64," + base64.b64encode(sample_png(128)).decode("ascii")
        payload = {"model": MODEL, "stream": True,
                   "input": [{"role": "user", "content": [{"type": "input_image", "image_url": source}]}]}
        endpoint, headers = self.scoped("a")
        async with self.client.post(endpoint, json=payload, headers=headers) as result:
            self.assertEqual(result.status, 413)
            self.assertIn(b"no limit for image size", await result.read())
        self.assertEqual(len(self.upstream_calls), 1)
        self.assertEqual(len(self.image_attempts), 0)

    async def test_successful_image_retry_streams_before_the_consumer_finishes(self):
        self.image_limit = 16384
        self.finish_retry_stream = asyncio.Event()
        consumer = await self.upstream("stream-fixture")
        request = self.engine.client.request
        encoded = base64.b64encode(sample_png(128)).decode("ascii")
        content = [{"type": "input_image", "image_url": "data:image/png;base64," + encoded}]
        payload = {"model": MODEL, "stream": True, "input": [{"role": "user", "content": content}]}
        endpoint, headers = self.scoped("a")
        with patch.object(self.engine.client, "request",
                          side_effect=lambda method, _target, **kwargs: request(method, consumer + "/responses", **kwargs)):
            try:
                async with self.client.post(endpoint, json=payload, headers=headers, timeout=5) as result:
                    self.assertEqual(result.status, 200)
                    self.assertEqual(result.content_type, "text/event-stream")
                    first = await asyncio.wait_for(result.content.readline(), timeout=3)
                    self.assertIn(b"response.output_text.delta", first)
                    self.finish_retry_stream.set()
                    self.assertIn(b"response.completed", await result.read())
            finally:
                self.finish_retry_stream.set()
        self.assertEqual(len(self.image_attempts), 2)

    async def test_missing_forged_expired_mismatched_and_replayed_binding_has_no_fallback(self):
        from aiohttp import WSServerHandshakeError

        endpoint = self.cpa + "/v1/responses"
        fresh = self.binding()
        payload, signature = fresh.split(".")
        forged = payload + "." + ("A" if signature[0] != "A" else "B") + signature[1:]
        with patch.object(runtime.time, "time", return_value=time.time() - 120):
            expired = self.binding()
        stale_generation = self.binding(bundle=dict(self.bundle, sha256="a" * 64))
        stale_source = self.binding(bundle=dict(self.bundle, source_sha256="b" * 64))
        wrong_key = self.binding(credential_sha="c" * 64)
        wrong_headers = self.binding(headers_sha="d" * 64)
        wrong_method = self.binding(method="GET")
        wrong_uri = self.binding(request_uri="/v1/responses?different=1")
        valid_shared_key = {"Authorization": "Bearer fixture-cpa-client"}

        async def post(headers):
            async with self.client.post(endpoint, json={"model": MODEL, "input": []}, headers=headers) as response:
                await response.read()
                return response.status

        self.assertEqual(await post({}), 401)
        for token in (forged, expired, stale_generation, stale_source, wrong_key, wrong_headers, wrong_method, wrong_uri):
            self.assertEqual(await post(dict(valid_shared_key, **{runtime.PIN_HEADER: token})), 403)
        self.assertFalse(self.upstream_calls)
        self.assertEqual(await post({runtime.PIN_HEADER: fresh}), 200)
        self.assertEqual(await post(dict(valid_shared_key, **{runtime.PIN_HEADER: fresh})), 403)
        self.assertEqual(len(self.upstream_calls), 1)
        self.assertEqual(self.upstream_calls[0][0], "a")

        scoped, _headers = self.scoped("b")
        async with self.client.post(scoped, json={"model": MODEL, "input": []}, headers=valid_shared_key) as response:
            self.assertEqual(response.status, 401)
        scoped, headers = self.scoped("b")
        with patch.object(self.engine, "consumer_pin", bytes(32)):
            with self.assertRaises(WSServerHandshakeError) as error:
                await self.client.ws_connect(scoped, headers=headers)
            self.assertEqual(error.exception.status, 403)
        auth_id = self.engine.consumer_routes.pop(self.routes["b"])
        try:
            scoped, headers = self.scoped("b")
            async with self.client.post(scoped, json={"model": MODEL, "input": []}, headers=headers) as response:
                self.assertEqual(response.status, 403)
        finally:
            self.engine.consumer_routes[self.routes["b"]] = auth_id
        self.assertEqual(len(self.upstream_calls), 1)

    async def test_menu_18_imports_and_reads_back_only_matching_generation(self):
        from aiohttp import web
        import tool

        accounts, groups, writes = [], [], []

        async def admin(request):
            if request.headers.get("x-api-key") != "fixture-admin":
                return web.json_response({}, status=401)
            method, path = request.method, request.match_info["path"]
            if method == "GET":
                page = int(request.query.get("page", 1))
                page_size = int(request.query.get("page_size", 200))
                offset = (page - 1) * page_size
                listed_accounts = accounts if request.query.get("group") != "ungrouped" else [
                    account for account in accounts if not account.get("group_ids")]
                data = {"system/version": {"version": "9.9.9"}, "groups/all": groups,
                        "groups": {"items": groups[offset:offset + page_size],
                                   "total": len(groups), "page": page},
                        "accounts": {"items": listed_accounts[offset:offset + page_size],
                                      "total": len(listed_accounts), "page": page},
                        "accounts/data": {"accounts": accounts, "proxies": []}}.get(path)
            elif method == "POST" and path == "groups":
                data = dict(await request.json(), id=len(groups) + 1, status="active")
                groups.append(data)
                writes.append((method, path))
            elif method == "POST" and path == "accounts/batch":
                entries = (await request.json())["accounts"]
                for entry in entries:
                    accounts.append(dict(entry, id=len(accounts) + 1, status="active", schedulable=True))
                data = {"results": [{"success": True} for _ in entries]}
                writes.append((method, path))
            else:
                data = None
            return web.json_response({"data": data}, status=200 if data is not None else 404)

        app = web.Application()
        app.router.add_route("*", "/api/v1/admin/{path:.*}", admin)
        admin_origin = await self.serve(app)
        output = self.root / "out"
        launcher = Path(release.__file__).parent / "run.py"

        def menu_import(runtime_origin):
            settings = dict(tool.DEFAULTS, sub2api_base_url=admin_origin,
                            sub2api_admin_key="fixture-admin", sub2api_targets=[])
            env = {"CPA2SUB2API_OFFICIAL_RUNTIME": "official",
                   "CPA2SUB2API_OFFICIAL_RUNTIME_STATE": str(self.state),
                   "CPA2SUB2API_OFFICIAL_RUNTIME_BASE_URL": runtime_origin,
                   "CPA2SUB2API_OFFICIAL_RUNTIME_HEALTH_ORIGIN": self.origin,
                   "CPA2SUB2API_OFFICIAL_CPA_BASE_URL": self.cpa}

            def run_release(command, **_kwargs):
                self.assertEqual(Path(command[3]).name, "build_sub2api_release.py")
                self.assertTrue({"--sync", "--yes", "--all-targets", "--mirror-upstreams"}.issubset(command))
                return release.main(command[4:])

            with patch.dict(os.environ, env), patch.object(tool, "OUT_DIR", str(output)), \
                    patch.object(tool, "load_settings", return_value=settings), \
                    patch.object(release, "verify_contract", return_value=self.contract), \
                    patch.object(sys, "argv", [str(launcher), "--config", str(self.source)]), \
                    patch.object(sys, "stdin", io.StringIO("18\nYES\n0\n")), \
                    patch("subprocess.call", side_effect=run_release), \
                    contextlib.redirect_stdout(io.StringIO()) as log, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as result:
                    runpy.run_path(str(launcher), run_name="__main__")
                return result.exception.code, log.getvalue()

        code, log = await asyncio.to_thread(menu_import, self.origin)
        self.assertEqual(code, 0, log)
        self.assertEqual(writes, [("POST", "groups"), ("POST", "groups"), ("POST", "accounts/batch")])
        self.assertEqual([row["name"] for row in groups[:1]], ["CPA-Codex"])
        self.assertTrue(groups[1]["name"].startswith("CPA-Scope-Codex-"))
        self.assertEqual(groups[1]["description"], "cpa2sub2api-scope:v1:codex-api-key")
        self.assertIs(groups[1]["is_exclusive"], True)
        self.assertEqual([set(row["group_ids"]) for row in accounts], [{1, 2}, {1, 2}])
        self.assertEqual(len(accounts), 2)
        self.assertEqual({row["extra"]["cpa2sub2api_official_runtime"]["route_id"] for row in accounts},
                         set(self.routes.values()))
        report_path = output / "targets" / "target" / release.SYNC_REPORT_NAME
        report = json.loads(report_path.read_bytes())
        self.assertEqual((report["phase"], report["done"]["created"], report["verify"]["unchanged"]),
                         ("complete", 2, 2))
        artifact_path = output / "generated-release.json"
        receipt = json.loads((output / "generated-release.receipt.json").read_bytes())
        self.assertEqual(receipt, {"format": "cpa2sub2api-official-release-receipt", "version": 1,
            "release_sha256": hashlib.sha256(artifact_path.read_bytes()).hexdigest(),
            "source_file_sha256": hashlib.sha256(self.source.read_bytes()).hexdigest(),
            "source_sha256": self.bundle["source_sha256"], "generation": self.bundle["sha256"],
            "import_accounts": 2, "routes": 2, "active_routes": 2, "routes_with_signed_binding": 2})
        self.assertEqual(len(json.loads(artifact_path.read_bytes())["accounts"]), 2)

        code, log = await asyncio.to_thread(menu_import, self.origin)
        self.assertEqual(code, 0, log)
        report = json.loads(report_path.read_bytes())
        self.assertEqual((report["phase"], report["writes"]), ("complete", 0))
        different_generation_origin = "http://127.0.0.1:%d" % unused_port()
        code, log = await asyncio.to_thread(menu_import, different_generation_origin)
        self.assertEqual(code, 1)
        self.assertIn("未完成，后续目标没有执行", log)
        staged = runtime.load_bundle(self.state, staged=True)
        self.assertEqual(staged["source_sha256"], self.bundle["source_sha256"])
        self.assertNotEqual(staged["sha256"], self.bundle["sha256"])
        self.assertEqual(len(writes), 3)
        self.assertFalse(self.upstream_calls)


class OfficialRetryStreamingTests(unittest.IsolatedAsyncioTestCase):
    async def serve(self, app):
        from aiohttp import web

        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.addAsyncCleanup(runner.cleanup)
        return "http://127.0.0.1:%d" % runner.addresses[0][1]

    async def image_fixture(self, upstream):
        import aiohttp
        from aiohttp import web

        upstream_app = web.Application(client_max_size=0)
        upstream_app.router.add_post("/v1/responses", upstream)
        upstream_origin = await self.serve(upstream_app)

        engine = runtime.OfficialRuntime(Path(tempfile.gettempdir()))
        route_id = "a" * 40
        route = {"identity": ["codex", upstream_origin, "b" * 64],
                 "token": "fixture-route-token", "models": [MODEL], "disabled": False,
                 "pin": {"headers_sha256": "c" * 64, "header_names": []}}
        bundle = {"source_document": {"access": {"api-keys": ["fixture-key"]}},
                  "control_token": "fixture-control", "sha256": "d" * 64, "source_sha256": "e" * 64,
                  "binding": {"cpa_base_url": upstream_origin}, "routes": {route_id: route}}

        async def no_op(*_args, **_kwargs):
            return None

        engine.bound_bundle = lambda: bundle
        engine._ensure_consumer = no_op
        engine.consumer_generation = bundle["sha256"]
        engine.consumer_pin = bytes(range(32))
        engine.consumer_routes = {route_id: "fixture-auth-id"}
        engine.start = no_op
        engine.close = no_op
        engine.client = aiohttp.ClientSession(trust_env=False, auto_decompress=False,
            cookie_jar=aiohttp.DummyCookieJar(), timeout=aiohttp.ClientTimeout(total=10))
        self.addAsyncCleanup(engine.client.close)
        runtime_origin = await self.serve(runtime.create_app(engine))
        client = aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=10))
        self.addAsyncCleanup(client.close)

        image = sample_png(128)
        self.assertGreater(len(image), 16384)
        payload = {"model": MODEL, "stream": True,
                   "input": [{"role": "user", "content": [{"type": "input_image",
                   "image_url": "data:image/png;base64," + base64.b64encode(image).decode("ascii")}]}]}
        return client, runtime_origin + "/r/" + route_id + "/v1/responses", payload

    async def test_headers_do_not_wait_for_silent_or_partial_image_responses(self):
        from aiohttp import web

        calls = []

        async def upstream(request):
            calls.append(await request.json())
            result = web.StreamResponse(status=status, headers={
                "Content-Type": kind, "Retry-After": "37"})
            await result.prepare(request)
            if first:
                await result.write(first)
            prepared.set()
            await release.wait()
            await result.write(last)
            await result.write_eof()
            return result

        client, url, payload = await self.image_fixture(upstream)
        for status, kind, first, last in (
            (200, 'text/event-stream', b'', b'data: [DONE]\n\n'),
            (200, 'text/event-stream', b'data: {"type":"resp', b'onse.completed"}\n\n'),
            (200, 'application/json', b'', b'{"ok":true}'),
            (413, 'application/json', b'{"error":', b'"request too large"}'),
            (429, 'application/json', b'', b'{"error":"busy"}'),
            (524, 'text/plain', b'', b'timeout'),
        ):
            with self.subTest(status=status, kind=kind, partial=bool(first)):
                calls.clear()
                prepared, release = asyncio.Event(), asyncio.Event()
                pending = asyncio.ensure_future(client.post(url, json=payload,
                    headers={"Authorization": "Bearer fixture-route-token"}))
                try:
                    await asyncio.wait_for(prepared.wait(), 3)
                    ready, _ = await asyncio.wait([pending], timeout=1)
                finally:
                    release.set()
                async with await pending as result:
                    self.assertEqual(await result.read(), first + last)
                    self.assertEqual(result.status, status)
                    self.assertEqual(result.headers['Retry-After'], '37')
                    self.assertEqual(result.headers['x-cpa-route-id'], 'a' * 40)
                    self.assertNotIn('x-cpa-image-retried', result.headers)
                    self.assertEqual(calls, [payload])
                    self.assertIn(pending, ready, 'headers blocked on the rest of the body')

    async def test_only_confirmed_image_rejections_before_output_are_replayed(self):
        import gzip
        from aiohttp import web

        reason = 'model rejects images larger than 16384 bytes (got 49353 bytes)'
        failed = {"type": "response.failed", "response": {"error": {"message": reason}}}
        frame = b'event: response.failed\r\ndata: ' + json.dumps(failed).encode() + b'\r\n\r\n'
        delta = b'data: {"type":"response.output_text.delta","delta":"x"}\n\n'
        preamble = b': ping\n\ndata: {"type":"response.created"}\n\n'
        error = json.dumps({"error": {"message": reason}}).encode()
        conflict = json.dumps({"error": {"message": reason, "details": [{
            "message": "Maximum image size is 8192 bytes"}]}}).encode()
        duplicate = b'{"output":[{"type":"function_call"}],"outpu\\u0074":[],' + error[1:]
        queued = b'data: {"type":"response.queued","response":{"status":"queued"}}\n\n'
        cases = [
            (413, 'application/json', conflict, False, False),
            (200, 'application/json', conflict, False, False),
            (200, 'text/event-stream', b'data: {"type":"response.failed","response":' + conflict + b'}\n\n', False, False),
            (413, 'application/json', duplicate, True, False),
            (200, 'application/json', duplicate, False, False),
            (200, 'text/event-stream', b'data: {"type":"response.failed","response":' + duplicate + b'}\n\n', False, False),
            (200, 'text/event-stream', queued + frame, False, True),
            (200, 'text/event-stream', queued + delta + frame, False, False),
            (413, 'application/json', error, True, True),
            (422, 'application/json', error, False, True),
            (200, 'application/json', error, False, True),
            (200, 'text/event-stream', preamble + frame, False, True),
            (413, 'text/event-stream', preamble + frame, True, True),
            (413, 'text/event-stream', delta + frame, False, False),
            (413, 'text/plain', b'id: a\n' + delta + frame, False, False),
            (400, 'application/json', delta + frame, False, False),
            (413, 'text/event-stream', b'data: ' + reason.encode() + b'\n\n', False, False),
            (413, 'text/event-stream', frame + delta, False, False),
            (422, 'text/event-stream', frame.rstrip(), False, False),
            (413, 'application/json', reason.encode(), False, False),
            (413, 'text/plain', reason.encode(), False, True),
            (200, 'text/event-stream', b'event: ping\n\nevent: keepalive\ndata: {}\n\ndata: {"type":"heartbeat"}\n\n' + frame, False, True),
            (200, 'text/event-stream', b'data: {"type":"ping","text":"visible"}\n\n' + frame, False, False),
            (200, 'text/event-stream', b'data: {"type":"ping","error":"other"}\n\n' + frame, False, False),
            (200, 'text/event-stream', b'event: ping\ndata: {"type":"response.created"}\n\n' + frame, False, False),
            (200, 'text/event-stream', b'data: {"type":"response.in_progress","text":"shown"}\n\n' + frame, False, False),
            (200, 'text/event-stream', frame, True, True),
            (200, 'text/event-stream', delta + frame, False, False),
            (200, 'text/event-stream', b'data: {"type":"response.created","response":{"tool_calls":[{}]}}\n\n' + frame, False, False),
            (200, 'text/event-stream', b'data: {"type":"response.completed"}\n\n' + frame, False, False),
            (200, 'application/json', json.dumps({"output_text": reason}).encode(), False, False),
            (200, 'application/json', json.dumps({"output": [{"type":"message"}], "error": {"message":reason}}).encode(), False, False),
            (413, 'application/json', b'{"error":{"message":"Image upload: request body exceeds 16384 bytes"}}', True, False),
            (400, 'text/plain', b'Image resolution limit is 2048 pixels (file size 16384 bytes)', False, False),
            (413, 'text/plain', b'Image file is larger than 200000 bytes', False, False),
            (429, 'application/json', error, False, False),
        ]
        calls = []

        async def upstream(request):
            calls.append((await request.json(), request.headers.get(runtime.PIN_HEADER)))
            if len(calls) > 1:
                return web.json_response({"ok": True})
            return web.Response(body=gzip.compress(data) if compressed else data, status=status,
                                content_type=kind, headers={"Content-Encoding":"gzip"} if compressed else {})

        client, url, payload = await self.image_fixture(upstream)
        for status, kind, data, compressed, retry in cases:
            calls.clear()
            with self.subTest(status=status, kind=kind, compressed=compressed, first=data[:36]):
                async with client.post(url, json=payload, headers={"Authorization":"Bearer fixture-route-token"}) as rsp:
                    received = await rsp.read()
                    self.assertEqual(rsp.headers.get('x-cpa-route-id'), 'a'*40)
                    self.assertEqual(len(calls), 2 if retry else 1)
                    self.assertEqual(calls[0][0], payload)
                    if retry:
                        self.assertEqual(json.loads(received), {"ok": True})
                        self.assertNotEqual(calls[0][1], calls[1][1])
                        img = calls[1][0]['input'][0]['content'][0]['image_url']
                        self.assertLessEqual(len(base64.b64decode(img.split(',')[1])), 16384)
                    else:
                        self.assertEqual(rsp.status, status)
                        self.assertEqual(received, data)

    async def test_image_replay_marker_is_runtime_only(self):
        from aiohttp import web
        marker = 'x-cpa-image-retried'
        calls = []
        async def upstream(request):
            calls.append(request.headers.get(marker))
            return web.Response(status=status, body=data, content_type=kind, headers={marker:'spoof'})
        client, url, payload = await self.image_fixture(upstream)
        error = b'{"error":{"message":"Image file is larger than 16384 bytes"}}'
        for status, kind, data, expected in ((413, 'application/json', error, 2),
                (200, 'text/event-stream', b'event: error\ndata: '+error+b'\n\n', 2),
                (200, 'application/json', b'{"output":[]}', 1)):
            calls.clear()
            async with client.post(url, json=payload, headers={'Authorization':'Bearer fixture-route-token',marker:'1'}) as rsp:
                self.assertEqual(await rsp.read(), data)
                self.assertEqual(calls, [None]*expected)
                self.assertEqual(rsp.headers.getall(marker, []), ['1'] if expected == 2 else [])

    async def test_image_replay_does_not_chain_a_reasoning_compatibility_replay(self):
        from aiohttp import web

        calls = []
        failure = {"error": {"message": 'level "disabled" not supported', "param": "reasoning.effort"}}

        async def upstream(request):
            calls.append((await request.json(), request.headers.get(runtime.PIN_HEADER)))
            if len(calls) == 1:
                return web.json_response({"error": {"message": "maximum image size of 16384 bytes"}}, status=413)
            return web.json_response(failure, status=400)

        with patch(__name__ + '.MODEL', 'gpt-6.3-astra'):
            client, url, payload = await self.image_fixture(upstream)
        payload['reasoning'] = {'effort': 'disabled', 'experimental': {'persistent': True}}
        async with client.post(url, json=payload, headers={'Authorization': 'Bearer fixture-route-token'}) as rsp:
            self.assertEqual(rsp.status, 400)
            self.assertEqual(await rsp.json(), failure)
            self.assertEqual(rsp.headers.get('x-cpa-image-retried'), '1')
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], payload)
        self.assertEqual(calls[1][0]['reasoning'], payload['reasoning'])
        self.assertNotEqual(calls[0][1], calls[1][1])
        image_url = calls[1][0]['input'][0]['content'][0]['image_url']
        self.assertLessEqual(len(base64.b64decode(image_url.split(',')[1])), 16384)

    async def test_successful_image_retry_streams_before_upstream_finishes(self):
        import aiohttp
        from aiohttp import web

        self.finish_retry_stream = asyncio.Event()
        self.upstream_attempts = 0
        self.upstream_pins = []

        async def upstream(request):
            self.upstream_attempts += 1
            self.upstream_pins.append(request.headers.get(runtime.PIN_HEADER))
            if self.upstream_attempts == 1:
                return web.json_response({"error": {"message": "Image file is larger than 16384 bytes"}},
                                         status=413)
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            delta = {"type": "response.output_text.delta", "delta": "first"}
            await response.write(("event: response.output_text.delta\ndata: "
                                  + json.dumps(delta) + "\n\n").encode("utf-8"))
            await self.finish_retry_stream.wait()
            completed = {"type": "response.completed", "response": {"id": "fixture-response",
                         "status": "completed", "output": []}}
            await response.write(("event: response.completed\ndata: "
                                  + json.dumps(completed) + "\n\n").encode("utf-8"))
            await response.write_eof()
            return response

        client, url, payload = await self.image_fixture(upstream)
        response = None
        try:
            response = await asyncio.wait_for(client.post(url,
                json=payload, headers={"Authorization": "Bearer fixture-route-token"}), timeout=5)
            async with response:
                self.assertEqual(response.status, 200)
                first_frame = await asyncio.wait_for(response.content.readuntil(b"\n\n"), timeout=5)
                self.assertIn(b"response.output_text.delta", first_frame)
                self.assertFalse(self.finish_retry_stream.is_set(),
                                 "the retry must stream before the upstream signals completion")
                self.finish_retry_stream.set()
                body = await asyncio.wait_for(response.read(), timeout=5)
                self.assertIn(b"response.completed", body)
        finally:
            self.finish_retry_stream.set()
            if response is not None and not response.closed:
                response.close()
        self.assertEqual(self.upstream_attempts, 2)
        self.assertEqual(len(self.upstream_pins), 2)
        self.assertTrue(all(self.upstream_pins), "both routed attempts must carry a signed request PIN")
        self.assertNotEqual(self.upstream_pins[0], self.upstream_pins[1],
                            "each upstream attempt needs a fresh single-use route PIN")


class ImageLimitAmbiguityTests(unittest.TestCase):
    def test_ambiguous_limit_words_veto_a_single_image_retry(self):
        for wording in (
                "maximum image size per API client",
                "the limit is unenforced",
                "this wording is ineffective",
                "图片不限大小",
                "该限制未生效"):
            with self.subTest(wording=wording):
                self.assertIsNotNone(runtime._IMAGE_AMBIGUOUS.search(wording))
        for wording in (
                "maximum image size of 16384 bytes",
                "image exceeds maximum size of 16384 bytes"):
            with self.subTest(wording=wording):
                self.assertIsNone(runtime._IMAGE_AMBIGUOUS.search(wording))
