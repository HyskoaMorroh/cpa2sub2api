import hashlib
import http.server
import threading
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import tool


class CPAManagementConfigTests(unittest.TestCase):
    def test_remote_read_uses_versioned_raw_config_endpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            missing_config = str(Path(folder) / "missing.yaml")
            settings = {
                "config_path": missing_config,
                "cpa_management_key": "fixture-key",
                "cpa_base_url": "https://cpa.example/base/",
            }
            with patch.object(tool, "project_path", return_value=missing_config), patch.object(
                    tool, "_http", return_value=(200, "source: raw\n")) as request:
                raw, source = tool.fetch_cpa_text(settings)

        self.assertEqual(raw, "source: raw\n")
        self.assertEqual(source, "https://cpa.example/base")
        request.assert_called_once()
        args, kwargs = request.call_args
        self.assertEqual(args[0], "GET")
        self.assertEqual(args[1], "https://cpa.example/base/v8/management/config.yaml?raw=true")
        self.assertEqual(args[2]["Authorization"], "Bearer fixture-key")
        self.assertEqual(args[2]["X-Management-Key"], "fixture-key")
        self.assertEqual(kwargs["timeout"], 30)


    def _read(self, replies, calls, http_retries=1):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(inner):
                calls.append(inner.path)
                status, headers, data = replies.pop(0) if replies else (410, {}, b'')
                inner.send_response(status)
                for name, value in headers.items():
                    inner.send_header(name, value)
                inner.end_headers()
                inner.wfile.write(data)

            def log_message(inner, *args):
                pass

        with tempfile.TemporaryDirectory() as folder, http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
            thread.start()
            try:
                missing = str(Path(folder) / 'missing.yaml')
                base = 'http://127.0.0.1:%s/base/' % server.server_port
                with patch.object(tool, 'load_settings', return_value={'http_retries':http_retries}), \
                     patch.object(tool, '_fallback_proxy', return_value=None), \
                     patch.object(tool, 'project_path', return_value=missing):
                    return tool.fetch_cpa_text({'config_path':missing,'cpa_management_key':'fixture-key','cpa_base_url':base})[0]
            finally:
                server.shutdown()
                thread.join(timeout=3)

    def _fetch_error(self, replies, calls, http_retries=1):
        try:
            self._read(replies, calls, http_retries=http_retries)
        except Exception as error:
            return error
        self.fail('fetch_cpa_text unexpectedly succeeded')

    def test_explicit_modern_cpa_version_blocks_legacy_fallback(self):
        for status, version in [(404, '8.2.0'), (405, 'v8.2.0'), (404, '8.2'), (404, '8.10.0')]:
            with self.subTest(status=status, version=version):
                calls = []
                error = self._fetch_error(
                    [(status, {'X-CPA-Version': version, 'X-Server-Version': '7.0.0'},
                      b'fixture-body-secret')],
                    calls, http_retries=3)
                self.assertIsInstance(error, tool.ApiError)
                self.assertEqual(error.status, status)
                self.assertEqual(calls, ['/base/v8/management/config.yaml?raw=true'])
                self.assertEqual(error.headers.get('x-cpa-version'), version)
                self.assertNotIn('fixture-body-secret', str(error))
                self.assertNotIn('fixture-key', str(error))

    def test_legacy_fallback_requires_missing_or_older_cpa_version(self):
        cases = [
            (404, {}, 'missing'),
            (404, {'X-CPA-Version': '8.1.29'}, 'older'),
            (405, {'X-CPA-Version': '8.1.29'}, 'older-405'),
            (404, {'X-CPA-Version': 'v7.9.1'}, 'older-v'),
            (404, {'X-CPA-Version': 'not-a-version'}, 'unparseable'),
            (404, {'X-Server-Version': '8.2.0'}, 'proxy-version-only'),
            (404, {'X-Server-Version': '8.2.0', 'X-CPA-Version': '8.1.29'}, 'cpa-version-wins'),
        ]
        for status, headers, label in cases:
            with self.subTest(label=label):
                calls = []
                raw = self._read(
                    [(status, headers, b''), (200, {}, b'raw: ok')], calls, http_retries=3)
                self.assertEqual(raw, 'raw: ok')
                self.assertEqual(calls, [
                    '/base/v8/management/config.yaml?raw=true',
                    '/base/v0/management/config.yaml',
                ])

    def test_cpa_version_gate_matches_upstream_parsing(self):
        cases = [
            (None, True),
            ('', True),
            ('   ', True),
            ('8.2.0', False),
            ('8.2', False),
            ('v8.2.0', False),
            ('  V8.2.0  ', False),
            ('8.10.0', False),
            ('8.2.0-rc.1', False),
            ('8.2.0+build', False),
            ('8.2-rc.1', True),
            ('8.2.', False),
            ('9.0', False),
            ('9', True),
            ('8', True),
            ('8.x', True),
            ('8.2rc1', True),
            ('8.1.29', True),
            ('v7.9.1', True),
            ('abc', True),
            ('8_2.0', True),
            ('8..2', True),
            ('+8.2', False),
            ('08.02', False),
            ('999999999999999999999.0', True),
        ]
        for version, expected in cases:
            with self.subTest(version=version):
                headers = {} if version is None else {'X-CPA-Version': version}
                error = tool.ApiError(404, '', 'https://cpa.example', headers)
                self.assertEqual(
                    tool._can_fallback_to_legacy_management(error), expected)

    def test_management_base_strips_only_exact_management_suffix(self):
        cases = [
            ('https://cpa.example/base/v8/management/',
             'https://cpa.example/base',
             'https://cpa.example/base/v8/management/config.yaml?raw=true'),
            ('https://cpa.example/base/v0/management',
             'https://cpa.example/base',
             'https://cpa.example/base/v8/management/config.yaml?raw=true'),
            ('https://cpa.example/base/v8',
             'https://cpa.example/base/v8',
             'https://cpa.example/base/v8/v8/management/config.yaml?raw=true'),
            ('https://cpa.example/base/v8/management-extra',
             'https://cpa.example/base/v8/management-extra',
             'https://cpa.example/base/v8/management-extra/v8/management/config.yaml?raw=true'),
            ('https://cpa.example/base/management',
             'https://cpa.example/base/management',
             'https://cpa.example/base/management/v8/management/config.yaml?raw=true'),
            ('https://cpa.example/base/V8/management',
             'https://cpa.example/base/V8/management',
             'https://cpa.example/base/V8/management/v8/management/config.yaml?raw=true'),
        ]
        for base, expected_source, expected_url in cases:
            with self.subTest(base=base), tempfile.TemporaryDirectory() as folder:
                missing = str(Path(folder) / 'missing.yaml')
                settings = {
                    'config_path': missing,
                    'cpa_management_key': 'fixture-key',
                    'cpa_base_url': base,
                }
                with patch.object(tool, 'project_path', return_value=missing), patch.object(
                        tool, '_http', return_value=(200, 'source: raw\n')) as request:
                    raw, source = tool.fetch_cpa_text(settings)
                self.assertEqual(raw, 'source: raw\n')
                self.assertEqual(source, expected_source)
                request.assert_called_once()
                self.assertEqual(request.call_args[0][1], expected_url)

    def test_normalized_management_base_is_reused_for_legacy_fallback(self):
        urls = []

        def reply(method, url, *args, **kwargs):
            urls.append(url)
            if len(urls) == 1:
                raise tool.ApiError(404, '', url, {'X-CPA-Version': '8.1.29'})
            return 200, 'raw: ok'

        with tempfile.TemporaryDirectory() as folder:
            missing = str(Path(folder) / 'missing.yaml')
            settings = {
                'config_path': missing,
                'cpa_management_key': 'fixture-key',
                'cpa_base_url': 'https://cpa.example/base/v8/management/',
            }
            with patch.object(tool, 'project_path', return_value=missing), patch.object(
                    tool, '_http', side_effect=reply):
                raw, source = tool.fetch_cpa_text(settings)
        self.assertEqual(raw, 'raw: ok')
        self.assertEqual(source, 'https://cpa.example/base')
        self.assertEqual(urls, [
            'https://cpa.example/base/v8/management/config.yaml?raw=true',
            'https://cpa.example/base/v0/management/config.yaml',
        ])

    def test_http_error_preserves_bounded_version_headers_without_credentials(self):
        delivered = []
        oversized = 's' * 4096

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(inner):
                delivered.append(inner.path)
                inner.send_response(404)
                inner.send_header('X-CPA-Version', '8.2.0')
                inner.send_header('X-Server-Version', oversized)
                inner.send_header('Set-Cookie', 'session=fixture-secret')
                inner.send_header('X-Unbounded', 'x' * 4096)
                inner.end_headers()
                inner.wfile.write(b'fixture-key response body')

            def log_message(inner, *args):
                pass

        with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
            thread.start()
            try:
                with self.assertRaises(tool.ApiError) as caught:
                    tool._http(
                        'GET',
                        'http://127.0.0.1:%d/v8/management/config.yaml?raw=true' % server.server_port,
                        {'Authorization': 'Bearer fixture-key'},
                        timeout=5, retries=1, _allow_proxy_fallback=False, _response_meta={})
            finally:
                server.shutdown()
                thread.join(timeout=3)
        error = caught.exception
        self.assertEqual(delivered, ['/v8/management/config.yaml?raw=true'])
        self.assertEqual(error.status, 404)
        self.assertEqual(error.headers.get('x-cpa-version'), '8.2.0')
        self.assertEqual(error.headers.get('X-CPA-Version'), '8.2.0')
        self.assertNotIn('set-cookie', error.headers)
        self.assertNotIn('x-unbounded', error.headers)
        self.assertLessEqual(len(error.headers.get('x-server-version')), 256)
        self.assertNotIn('fixture-key', str(error))
        self.assertNotIn('fixture-secret', repr(error.headers))
        self.assertNotIn('response body', str(error))

    def test_retry_errors_keep_the_last_cpa_version_header(self):
        for status in (429, 503):
            with self.subTest(status=status):
                delivered = []

                class Handler(http.server.BaseHTTPRequestHandler):
                    def do_GET(inner):
                        delivered.append(inner.path)
                        inner.send_response(status)
                        inner.send_header(
                            'X-CPA-Version', '8.1.29' if len(delivered) == 1 else '8.2.0')
                        inner.end_headers()
                        inner.wfile.write(b'retry body')

                    def log_message(inner, *args):
                        pass

                with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
                    thread = threading.Thread(
                        target=server.serve_forever, args=(.01,), daemon=True)
                    thread.start()
                    try:
                        with patch.object(tool.time, 'sleep'), self.assertRaises(
                                tool.ApiError) as caught:
                            tool._http(
                                'GET',
                                'http://127.0.0.1:%d/v1/test' % server.server_port,
                                timeout=5, retries=2, _allow_proxy_fallback=False,
                                _response_meta={})
                    finally:
                        server.shutdown()
                        thread.join(timeout=3)
                error = caught.exception
                self.assertEqual(len(delivered), 2)
                self.assertEqual(error.status, status)
                self.assertEqual(
                    error.headers.get('X-CPA-Version'), '8.2.0')
                self.assertNotIn('retry body', str(error))

    def test_route_errors_are_not_retried_and_keep_cpa_version(self):
        for status in (404, 405):
            with self.subTest(status=status):
                delivered = []

                class Handler(http.server.BaseHTTPRequestHandler):
                    def do_GET(inner):
                        delivered.append(inner.path)
                        inner.send_response(status)
                        inner.send_header('X-CPA-Version', '8.1.29')
                        inner.end_headers()
                        inner.wfile.write(b'route missing')

                    def log_message(inner, *args):
                        pass

                with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
                    thread = threading.Thread(
                        target=server.serve_forever, args=(.01,), daemon=True)
                    thread.start()
                    try:
                        with patch.object(tool.time, 'sleep'), self.assertRaises(
                                tool.ApiError) as caught:
                            tool._http(
                                'GET',
                                'http://127.0.0.1:%d/v8/management/config.yaml?raw=true'
                                % server.server_port,
                                timeout=5, retries=3, _allow_proxy_fallback=False,
                                _response_meta={})
                    finally:
                        server.shutdown()
                        thread.join(timeout=3)
                self.assertEqual(delivered, ['/v8/management/config.yaml?raw=true'])
                self.assertEqual(caught.exception.status, status)
                self.assertEqual(
                    caught.exception.headers.get('x-cpa-version'), '8.1.29')

    def test_api_error_message_redacts_url_credentials(self):
        error = tool.ApiError(
            404, 'fixture-key', 'https://fixture-user:fixture-pass@cpa.example/base')
        rendered = str(error)
        self.assertIn('HTTP 404', rendered)
        self.assertNotIn('fixture-user', rendered)
        self.assertNotIn('fixture-pass', rendered)
        self.assertNotIn('fixture-key', rendered)

    def test_raw_etag_is_checked_before_decoding_and_normalizing(self):
        original = b'\xef\xbb\xbf# raw\r\nport: 1000\r\n'
        tag = {'ETag':'"' + hashlib.sha256(original).hexdigest() + '"'}
        for data, expected in [(original,1),(b'port: 1000\n',2)]:
            with self.subTest(expected=expected):
                calls = []
                raw = self._read([(200,tag,data),(200,{},original)], calls)
                self.assertEqual(raw.lstrip('\ufeff'), original.decode('utf-8-sig'))
                self.assertEqual(calls, ['/base/v8/management/config.yaml?raw=true','/base/v0/management/config.yaml'][:expected])

    def test_changed_or_unverified_legacy_config_is_rejected(self):
        for headers, content in [({},b'changed: true'),({'ETag':'"'+'2'*64+'"'},b'original: true')]:
            calls = []
            digest = hashlib.sha256(b'original: true').hexdigest()
            with self.assertRaises((tool.ApiError,RuntimeError)):
                self._read([(200,{'ETag':'"'+digest+'"'},b'projected: true'),(200,headers,content)],calls)
            self.assertEqual(len(calls),2)

    def test_legacy_route_only_for_missing_method_or_path(self):
        for status in (404,405,401,403,429,500,502,503,504):
            with self.subTest(status=status):
                calls = []
                replies = [(status,{},b'')]*4 if status not in (404,405) else [(status,{},b''),(200,{},b'raw: ok')]
                if status in (404,405):
                    self.assertEqual(self._read(replies,calls),'raw: ok')
                    self.assertEqual(calls[-1],'/base/v0/management/config.yaml')
                else:
                    with self.assertRaises(tool.ApiError):
                        self._read(replies,calls)
                    self.assertEqual(set(calls),{'/base/v8/management/config.yaml?raw=true'})

    def test_management_does_not_send_headers_to_redirect_target(self):
        delivered = []
        class OtherOrigin(http.server.BaseHTTPRequestHandler):
            def do_GET(inner):
                delivered.append(True)
                inner.send_response(200)
                inner.end_headers()

            def log_message(inner,*args):
                pass
        with http.server.HTTPServer(('127.0.0.1',0), OtherOrigin) as destination:
            thread = threading.Thread(target=destination.serve_forever,args=(.01,),daemon=True)
            thread.start()
            try:
                with self.assertRaises(tool.ApiError):
                    self._read([(302,{'Location':'http://127.0.0.1:%s/other'%destination.server_port},b'')],[])
                self.assertEqual(delivered,[])
            finally:
                destination.shutdown()
                thread.join(timeout=3)

    def test_local_file_still_wins_and_network_failure_keeps_the_endpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder)/'config.yaml'
            settings = {'cpa_base_url':'https://cpa.example', 'cpa_management_key':'fixture-key'}
            with patch.object(tool, 'project_path', return_value=str(config)), \
                 patch.object(tool, '_http', side_effect=tool.ApiError(0,'network','<redacted>')) as request:
                with self.assertRaises(tool.ApiError):
                    tool.fetch_cpa_text(settings)
                request.assert_called_once()
                config.write_bytes(b'local: ok')
                self.assertEqual(tool.fetch_cpa_text(settings)[0],'local: ok')
                request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
