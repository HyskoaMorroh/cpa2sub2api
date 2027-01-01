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


    def _read(self, replies, calls):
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
                with patch.object(tool, 'load_settings', return_value={'http_retries':1}), \
                     patch.object(tool, '_fallback_proxy', return_value=None), \
                     patch.object(tool, 'project_path', return_value=missing):
                    return tool.fetch_cpa_text({'config_path':missing,'cpa_management_key':'fixture-key','cpa_base_url':base})[0]
            finally:
                server.shutdown()
                thread.join(timeout=3)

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
