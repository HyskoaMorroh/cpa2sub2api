import base64
import io
import json
import random
import unittest

from PIL import Image

import image_normalize
from official_cpa_runtime import _image_limit_from_error


def sample_png(size, mode="RGB"):
    pixels = random.Random(7).randbytes(size * size * len(mode))
    image = Image.frombytes(mode, (size, size), pixels)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class ImageNormalizeTests(unittest.TestCase):
    def test_provider_denials_veto_image_replay_before_matching_limits(self):
        error = {"message": "Maximum image size is 17 KiB per image"}
        causes = [{"status": status} for status in (401, "402", 403, "429")]
        causes.extend([{"code": "payment_required"}, {"code": "permission_error"},
                       {"type": "subscription_error"}])
        for cause in causes:
            with self.subTest(cause=cause):
                self.assertIsNone(_image_limit_from_error(json.dumps({"error": error, "cause": cause}).encode()))
                self.assertEqual(_image_limit_from_error(json.dumps({"error": error, "metadata": cause}).encode()), 17408)

    def test_qualified_image_limits_require_an_enforced_single_image_cap(self):
        for text, cap in (
                ('Maximum image size is 16 KiB. Payment required.', None),
                ('图片最大为16 KiB，所有附件加起来', None),
                ('图片限制为16 KiB，现已放开', None),
                ('图片最大为16 KiB，这只是个例子', None),
                ('Maximum image size is 16 KiB (payment_required)', None),
                ('Image size limit is 16 KiB per 60 seconds', None),
                ('Maximum image size is 16 KiB per 10 requests', None),
                ('Maximum image size is 16 KiB for 4 images', None),
                ('Maximum image size is 16 KiB / 3 uploads', None),
                ('Maximum image size is 16 KiB every 5 mins', None),
                ('单张图片限制为 16 KiB，每 10 秒', None),
                ('单张图片限制为 16 KiB，当前渠道无大小限制', None),
                ('单张图片限制为 16 KiB，当前渠道不设限', None),
                ('单张图片限制为 16 KiB，已豁免', None),
                ('图片上限为 16 KiB，每 3 张图片', None),
                ('Maximum image size is 16 KiB (ignored)', None),
                ('Maximum image size is 16 KiB (informational only)', None),
                ('Maximum image size is 16 KiB. Enforcement is off.', None),
                ('Maximum image size is 16 KiB (exempt)', None),
                ('Maximum image size is 16 KiB per 50 API calls', None),
                ('Maximum image size is 16 KiB for both images', None),
                ('Maximum image size is 16 KiB per 5s', None),
                ('Maximum image size is 16 KiB for this request', None),
                ('Maximum image size is 16 KiB for the whole payload', None),
                ('Image size limit is 16 KiB', 16384),
                ('Maximum image size is 16 KiB / image', 16384),
                ('Maximum image size is 16 KiB per image', 16384),
                ('Maximum image size is 16 KiB for images', 16384),
                ('图片上限为 16 KiB，每 1 张图片', 16384),
                ('图片上限为 16 KiB，每一张', 16384),
                ('Maximum image size is 16 KiB for multiple images', None),
                ('此图片超过 20 KiB，实际限制为 16 KiB', 16384),
                ('The image is 20 KiB, the actual per-image limit is 16 KiB.', 16384),
                ('model rejects images larger than 16384 bytes (got 49353 bytes)', 16384),
        ):
            with self.subTest(text=text):
                self.assertEqual(_image_limit_from_error(text.encode()), cap)
                body = json.dumps({"error": {"message": text}}, ensure_ascii=False).encode()
                self.assertEqual(_image_limit_from_error(body), cap)

    def test_qualified_limits_do_not_reencode_or_replay_inline_content(self):
        from official_cpa_runtime import _image_retry_body
        picture = sample_png(128)
        self.assertGreater(len(picture), 16384)
        data = "data:image/png;base64," + base64.b64encode(picture).decode()
        part = {"type": "input_image", "image_url": data}
        body = json.dumps({"input": [{"role": "user", "content": [part]}]}).encode()
        for reason in ("Image size limit is 16 KiB per 60 seconds", "Maximum image size is 16 KiB for 4 images",
                       "单张图片限制为 16 KiB，当前渠道无大小限制", "Maximum image size is 16 KiB (ignored)",
                       'Maximum image size is 16 KiB. Payment required.',
                       '图片最大为16 KiB，所有附件加起来',
                       '图片限制为16 KiB，现已放开',
                       '图片最大为16 KiB，这只是个例子',
                       'Maximum image size is 16 KiB (payment_required)',
                       "Maximum request size 30 MB", "Maximum image size 16 KiB (exempt)"):
            with self.subTest(reason=reason):
                self.assertIsNone(_image_retry_body(body, reason=reason.encode()))
                self.assertEqual(json.loads(body)["input"][0]["content"][0]["image_url"], data)
        reduced = _image_retry_body(body, reason=b"Maximum image size is 16 KiB per image")
        encoded = json.loads(reduced)["input"][0]["content"][0]["image_url"]
        self.assertLessEqual(len(base64.b64decode(encoded.split(",")[1])), 16384)
        self.assertIsNone(_image_retry_body(reduced, reason=b"Maximum image size is 16 KiB per image"))

    def test_default_is_passthrough_and_keeps_compatibility_constant(self):
        raw = sample_png(600)
        self.assertGreater(len(raw), image_normalize.MAX_IMAGE_BYTES)
        value = {'image_url': 'data:image/png;base64,' + base64.b64encode(raw).decode('ascii')}
        original = value['image_url']
        normalized, changed = image_normalize.normalize(value)
        self.assertIs(normalized, value)
        self.assertEqual(changed, 0)
        self.assertEqual(value['image_url'], original)
        self.assertEqual(image_normalize.MAX_IMAGE_BYTES, 1024 * 1024)

    def test_conflicting_image_error_code_or_non_image_budget_vetoes_retry(self):
        message = 'Maximum image size is 10 KB'
        for code in ('too_many_requests',
                     'content_filter',
                     'content_policy_violation',
                     'image_not_supported',
                     'model_does_not_support_images',
                     'unsupported_mime_type',
                     'invalid_base64',
                     'invalid_file_type',
                     'image_parse_error',
                     'token_limit_exceeded',
                     'Unsupported file type',
                     'The image cannot be decoded',
                     'image_decode_error',
                     'invalid_image_format',
                     'image_too_small', 'unsupported_image', 'unsupported_image_format',
                     'auth_token_expired',
                     'invalid_token',
                     'permission_denied',
                     'unsupported_media_type',
                     'invalid_image_format',
                     'image_moderation_blocked'):
            with self.subTest(code=code):
                for envelope in ({'error': {'code': code, 'message': message}},
                                 {'error': {'message': message, 'details': [{'reason': code}]}}):
                    self.assertIsNone(_image_limit_from_error(json.dumps(envelope).encode()))
        for reason in ('Maximum image size is 10 KB per user',
                       'Maximum image size is 10 KB per organization',
                       'Maximum image size is 10 KB per key',
                       'Maximum image size is 10 KB for each API key',
                       'Maximum image size is 10 KB per project',
                       'Maximum image size is 10 KB per workspace',
                       'Maximum image size is 10 KB per team',
                       'Maximum image size is 10 KB per-user',
                       'Maximum image size is 10 KB /user',
                       'Maximum image size is 10 KB per tenant',
                       'Maximum image size is 10 KB per month',
                       'Maximum image size is 10 KB per minute',
                       'Maximum image size is 10 KB per API key',
                       'Maximum image size is 10 KB per organisation',
                       'Maximum image size is 10 KB per device',
                       'Maximum image size is 10 KB per IP',
                       'Maximum image size is 10 KB per file batch',
                       'Maximum image size is 10 KB (no longer enforced)',
                       '单张图片限制为 10 KB，但限制已移除',
                       '每个用户图片上限为10 KB',
                       '单张图片限制为 10 KB，但已失效',
                       '单张图片限制为 10 KB，已取消该限制',
                       '单张图片限制为 10 KB，但仅为历史值',
                       '图片最大 10 KB，模型不支持图片'):
            with self.subTest(reason=reason):
                self.assertIsNone(_image_limit_from_error(reason.encode()))
        self.assertEqual(_image_limit_from_error(b'Maximum image size is 10 KB per image'), 10000)
        self.assertEqual(_image_limit_from_error('单张图片限制为 10 KB'.encode()), 10000)

    def test_only_enforced_image_caps_are_actionable(self):
        for message in ('Old image limit is 10 KB',
                        'Former image limit is 10 KB',
                        'Maximum image size is 10 KB for all the images together',
                        'Maximum image size is 10 KB for both images',
                        '单张图片限制为 10 KB（已过期）',
                        '单张图片限制为 10 KB，实际上没有上限',
                        '单张图片限制为 10 KB，仅作示例',
                        'Maximum image size is 10 KB (now inactive)',
                        'Maximum image size is 10 KB (example only)',
                        'Maximum image size is 10 MB/s',
                        'Maximum image size is 10 KB/min',
                        'Image limit is 10 KiB per sec',
                        '单张图片限制为 10 KB/秒',
                        '每秒单张图片限制为 10 KB',
                        'Image limit is 10 KB. This image is corrupted',
                        'Image limit is 10 KB. 图片已损坏',
                        'Image limit is 10 KB per token',
                        '已废弃单张图片限制为 10 KB',
                        '单张图片限制为 10 KB，原先上限',
                        'Maximum image size is 10 KB (obsolete)',
                        'Image limit is 10 KB per 1000 tokens',
                        '单张图片限制为10 KB，按量计费',
                        'Maximum image size is 10 KB for all uploads',
                        'Maximum image size is 10 KB (suggested)',
                        '单张图片限制为 10 KB（仅供参考）',
                        'Maximum image size is 10 KB across both images',
                        'Maximum image size is 10 KB (including all files)',
                        '单张图片限制为 10 KB，实际无上限',
                        '单张图片限制为 10 KB（未生效）',
                        'Image limit is 10 KB (soft limit)',
                        'Image limit is 10 KB but can be exceeded',
                        'Maximum image size of 10 KB has been lifted',
                        '单张图片限制为 10 KB，但不生效',
                        '单张图片限制为10 KB，现不限大小',
                        'Images limit is 10 KB across the batch',
                        'Images limit is 10 KB across all input',
                        '图片大小不超过 10 KB，限整批',
                        'Image limit is 10 KB but permitted to exceed',
                        'Maximum image size is 10 KB; waived'):
            with self.subTest(message=message):
                self.assertIsNone(_image_limit_from_error(message.encode()))
        for message in ('图片大小不超过 10 KB',
                        '图片不能大于 10 KB',
                        'Image size must be <= 10 KB',
                        'Image size must be ≤ 10 KB',
                        'Each image must be less than 10 KB',
                        'Image must be no more than 10 KB',
                        'Image must be smaller than 10 KB'):
            with self.subTest(message=message):
                envelope = {'error': {'code': 'unsupported_image_size', 'message': message}}
                self.assertEqual(_image_limit_from_error(json.dumps(envelope).encode()), 10000)

    def test_fractional_image_bytes_and_nested_invalid_input(self):
        for message, expected in (('Maximum image size is 1.001 MB', 1001000),
                                  ('Maximum image size is 1.003 KB', 1003),
                                  ('Maximum image size is 1.003 KiB', 1027),
                                  ('Maximum image size is 10 KB/image', 10000)):
            with self.subTest(message=message):
                self.assertEqual(_image_limit_from_error(message.encode()), expected)
        for cause in ('This image is corrupted', '图片已损坏'):
            error = {'message': 'Image size limit is 16 KiB', 'cause': {'message': cause}}
            self.assertIsNone(_image_limit_from_error(json.dumps({'error': error}).encode()))

    def test_permission_is_not_a_size_rejection(self):
        for reason in ('Images larger than 16384 bytes are supported', 'Image exceeds 16384 bytes, but accepted',
                       '支持图片大于 16384 字节', '单张图片大小超过 16384 字节，但可以上传'):
            with self.subTest(reason=reason):
                self.assertIsNone(_image_limit_from_error(reason.encode()))

    def test_png_color_key_transparency_survives_reduction(self):
        for mode, key in [('L', 0), ('RGB', (0, 0, 0))]:
            with self.subTest(mode=mode):
                source = Image.open(io.BytesIO(sample_png(160, mode)))
                source.paste(key, (0, 0, 52, 52))
                out = io.BytesIO()
                source.save(out, format='PNG', transparency=key)
                self.assertGreater(len(out.getvalue()), 16384)
                reduced, fmt = image_normalize._shrink(out.getvalue(), 16384)
                self.assertEqual(fmt, 'PNG')
                self.assertLessEqual(len(reduced), 16384)
                self.assertEqual(Image.open(io.BytesIO(reduced)).convert('RGBA').getpixel((2, 2))[3], 0)

    def test_image_rejection_requires_end_of_stream(self):
        import asyncio, json, zlib
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from official_cpa_runtime import _peek_image_error, _image_error_frame
        reason = b'Image file is larger than 16384 bytes'
        error = {'message': reason.decode()}
        def frame(value):
            return b'data: ' + json.dumps(value).encode() + b'\n\n'
        rejected = frame({'type':'response.failed','response':{'error':error}})
        tool = frame({'type':'response.output_item.added','item':{'type':'function_call'}})
        for encoding in ('identity','gzip'):
            for tail, allowed in ((tool,False),(b'data: [DONE]\n\n',True),(b': end\n\n',True),(b'data: {',False)):
                with self.subTest(encoding=encoding, tail=tail[:25]):
                    head, rest = rejected, tail
                    if encoding == 'gzip':
                        compressor = zlib.compressobj(wbits=31)
                        head = compressor.compress(rejected) + compressor.flush(zlib.Z_SYNC_FLUSH)
                        rest = compressor.compress(tail) + compressor.flush()
                    content = SimpleNamespace(read=AsyncMock(side_effect=[head,rest,b'']), at_eof=lambda: False)
                    response = SimpleNamespace(status=200, headers={'Content-Type':'text/event-stream','Content-Encoding':encoding}, content=content)
                    self.assertEqual(asyncio.run(_peek_image_error(response)), (head+rest, reason if allowed else b''))
        for extra in ({'content':'text'}, {'part':{'type':'text'}}, {'result':'x'}, {'text':{'value':'visible'}}, {'tool_call':{'name':'tool'}}):
            for envelope in ({'type':'error','error':error,**extra},{'type':'response.failed','response':{'error':error,**extra}}):
                self.assertEqual(_image_error_frame(frame(envelope)), b'')
                self.assertIsNone(_image_limit_from_error(json.dumps(envelope).encode()))
        opening = frame({'type':'response.created','response':{'text':{'format':{'type':'text'},'verbosity':'low'},'output':[]}})
        self.assertEqual(_image_error_frame(opening + rejected), reason)

    def test_broken_diagnostic_keeps_the_wire_prefix_and_vetoes_retry(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from official_cpa_runtime import _peek_image_error
        raw = b'Image file is larger than 16384 bytes'
        content = SimpleNamespace(read=AsyncMock(side_effect=[raw, OSError()]), at_eof=lambda: False)
        response = SimpleNamespace(status=413, headers={'Content-Type': 'text/plain'}, content=content)
        self.assertEqual(asyncio.run(_peek_image_error(response)), (raw, b''))

    def test_auth_and_committed_responses_never_trigger_compatibility_replays(self):
        import json
        from official_cpa_runtime import _persistent_effort_fallback_body
        request = b'{"model":"gpt-6.3-astra","reasoning":{"effort":"disabled"}}'
        error = {'message': 'level "disabled" not supported. Image size exceeds maximum of 16384 bytes'}
        encode = lambda value: json.dumps(value).encode()
        self.assertIsNotNone(_persistent_effort_fallback_body(request, encode({'error': error})))
        for rejected in [{'error': dict(error, code='auth_unavailable')},
                         {'error': dict(error, message='no auth available. ' + error['message'])},
                         {'error': error, 'response': {'item': {'type': 'function_call'}}},
                         {'error': error, 'output': [{'type': 'message'}]},
                         {'error': error, 'status': 'incomplete'}]:
            self.assertIsNone(_persistent_effort_fallback_body(request, encode(rejected)))
            self.assertIsNone(_image_limit_from_error(encode(rejected)))


    def test_nested_limits_must_agree_before_replaying(self):
        import json
        from official_cpa_runtime import _persistent_effort_fallback_body
        primary = 'Image file is larger than 16384 bytes'
        for other, cap in [('Maximum image size is 8192 bytes', None),
                           ('Maximum image size is 16 KiB', 16384),
                           ('Maximum image size is 16 KB', None),
                           ('Image exceeds 8 KiB. Maximum image size is 16 KiB', None),
                           ('received 25000 bytes', 16384),
                           ('No limit per image', None)]:
            with self.subTest(other=other):
                error = {'error': {'message': primary, 'cause': {'details': [{'message': other}]}}}
                self.assertEqual(_image_limit_from_error(json.dumps(error).encode()), cap)
        disabled = b'{"model":"gpt-6.3-astra","reasoning":{"effort":"disabled"}}'
        rejection = b'{"error":{"message":"level \\"disabled\\" not supported"}}'
        duplicate = b'{"previous_response_id":"bound","previous_response_id":"",' + disabled[1:]
        hidden = b'{"output":[{"type":"function_call"}],"output":[],' + rejection[1:]
        self.assertIsNone(_persistent_effort_fallback_body(duplicate, rejection))
        self.assertIsNone(_persistent_effort_fallback_body(disabled, hidden))
        self.assertIsNotNone(_persistent_effort_fallback_body(disabled, rejection))

    def test_full_error_must_confirm_a_single_hard_image_limit(self):
        for text in ('image size limit is 1MB. Total size of all images combined.',
                     'Maximum image size: 16 MB. This is a recommendation only.',
                     '图片限制为 10 MB。但此系所有图片的总大小，不是单张',
                     'Each image exceeds 16 KB. Maximum image size is 12 KB.',
                     'Image exceeds 16384 bytes. Quota exhausted.',
                     'Image limit is 16 MB. This is not enforced.'):
            with self.subTest(text=text):
                self.assertIsNone(_image_limit_from_error(text.encode()))
        for text, limit in [('此图片超过 20 MB，实际限制为 10 MB', 10000000),
                            ('Image exceeds max size of 20 MB', 20000000),
                            ('图片最大允许大小为 20MB', 20000000)]:
            with self.subTest(text=text):
                self.assertEqual(_image_limit_from_error(text.encode()), limit)

    def test_compatibility_fallbacks_never_replay_conflicting_envelopes_or_bound_actions(self):
        import json
        from official_cpa_runtime import _image_error_frame, _persistent_effort_fallback_body
        request = {'model': 'gpt-6.3-astra', 'reasoning': {'effort': 'disabled'}}
        error = {'message': 'level "disabled" not supported. Image exceeds 16384 bytes'}
        encode = lambda v: json.dumps(v).encode()
        for extra in ({'status': 'cancelled'}, {'type': 'response.done'}, {'usage': {'output_tokens': 3}},
                      {'response': {'usage': {'completion_tokens': 1}}}, {'error': dict(error, code='invalid_api_key')},
                      {'code': 'insufficient_quota'}, {'response': {'code': 'session_turn_limit_exceeded'}},
                      {'error': dict(error, detail='Recommendation only.')}, {'status': 'canceled'}):
            with self.subTest(extra=extra):
                value = encode({'error': error, **extra})
                self.assertIsNone(_image_limit_from_error(value))
                self.assertEqual(_image_error_frame(b'event: response.failed\ndata: ' + value + b'\n\n'), b'')
                if 'Recommendation' not in str(extra):
                    self.assertIsNone(_persistent_effort_fallback_body(encode(request), value))
        for binding in ({'store': True}, {'conversation': 'bound'}, {'previous_response_id': 'id'}, {'background': True}):
            with self.subTest(binding=binding):
                self.assertIsNone(_persistent_effort_fallback_body(encode(dict(request, **binding)), encode({'error': error})))

    def test_two_byte_figures_need_an_explicit_limit_and_non_image_periods_are_excluded(self):
        for suffix in (' per message', ' per batch', ' for the entire request', ' per minute',
                       '. This cap is disabled.', '，该限制已取消', '，每批次合计', '，按每条消息计算',
                       ', limit is 12 KiB', ' per account', ' per API call', ' per conversation'):
            with self.subTest(suffix=suffix):
                self.assertIsNone(_image_limit_from_error(('Image size limit is 16 KiB' + suffix).encode()))
        for message in ('Image is larger than 20 MB, actual limit is 16 MB',
                        'Image size exceeds 16 MB (received 20 MB)', '此图片超过 20 MB，实际限制为 16 MB'):
            self.assertEqual(_image_limit_from_error(message.encode()), 16000000)
        self.assertIsNone(_image_limit_from_error(b'Image is larger than 20 MB, 16 MB'))

    def test_model_modality_stream_limits_or_committed_actions_never_trigger_a_replay(self):
        import json
        from official_cpa_runtime import _image_error_frame, _persistent_effort_fallback_body
        request = b'{"model":"gpt-6.3-astra","reasoning":{"effort":"disabled"}}'
        message = 'level "disabled" not supported. Image exceeds 16384 bytes'
        for other in ({'code': 'model_not_found'}, {'detail': 'Model example does not exist'},
                      {'detail': '本站只收文本，请去掉图片、音频、文件等非文本内容'},
                      {'code': 'unsupported_input_modality'}, {'message': 'This endpoint only accepts text'},
                      {'type': 'upstream_stream_duration_exceeded'},
                      {'detail': 'Upstream response exceeded the maximum stream duration'},
                      {'message': 'Upstream HTTP/2 stream failed'}, {'type': 'response.function_call_arguments.delta'},
                      {'status_code': 429}, {'http_status': '403'}, {'error': {'cause': {'code': 'model_not_found'}}},
                      {'usage': {'output_tokens': 1}}, {'output': [{'type': 'function_call'}]}):
            with self.subTest(conflicting_fields=list(other)):
                rejected = json.dumps({'error': {'message': message}, 'response': other}).encode()
                self.assertIsNone(_image_limit_from_error(rejected))
                self.assertEqual(_image_error_frame(b'event: response.failed\ndata: ' + rejected + b'\n\n'), b'')
                self.assertIsNone(_persistent_effort_fallback_body(request, rejected))

    def test_conflicting_sse_event_and_payload_do_not_trigger_image_replay(self):
        from official_cpa_runtime import _image_error_frame
        data = b'data: {"type":"response.failed","error":{"message":"Image exceeds 16384 bytes"}}\n\n'
        self.assertEqual(_image_error_frame(b'event: response.output_text.delta\n' + data), b'')
        self.assertEqual(_image_error_frame(b'event: error\nevent: response.completed\n' + data), b'')
        self.assertEqual(_image_error_frame(b'event: response.failed\n' + data), b'Image exceeds 16384 bytes')

    def test_metadata_instructions_and_tool_arguments_are_not_photographs(self):
        import copy
        encoded = base64.b64encode(sample_png(128)).decode('ascii')
        source = 'data:image/png;base64,' + encoded
        item = {'type': 'input_image', 'image_url': source}
        payload = {'metadata': {'image_url': source}, 'tools': [{'example': item.copy()}],
                   'input': [{'type': 'custom_tool_call_output', 'output': [item.copy()]},
                             {'type': 'function_call', 'arguments': {'image_url': source}}]}
        original = copy.deepcopy(payload)
        result, changed = image_normalize.normalize(payload, 16384)
        self.assertEqual(changed, 1)
        self.assertNotEqual(result['input'][0], original['input'][0])
        self.assertEqual(result['input'][1], original['input'][1])
        self.assertEqual(result['metadata'], original['metadata'])
        self.assertEqual(result['tools'], original['tools'])

    def test_specific_rejection_is_required_and_actual_size_is_never_the_cap(self):
        for msg in ['Images exceeding 16 KiB are allowed', 'Image exceeds 16 KiB but is allowed',
                    'Maximum image size of 16 KiB is recommended', 'Image exceeds 16 KiB, no restriction',
                    '所有图片大小不能超过 16 KiB', '全部图片大小不能超过 16 KiB',
                    'Image exceeds 16 KiB per request', 'Image exceeds 16 KiB, rejected for format only']:
            with self.subTest(msg=msg):
                self.assertIsNone(_image_limit_from_error(msg.encode()))
        for msg in ['Image exceeds the maximum size of 16 KiB (received 40 KiB)',
                    'Image must be less than 16384 bytes', 'Maximum size for each image is 16384 bytes',
                    '每张图片大小不得超过 16384 字节', 'Image too large: max 16 KiB per image']:
            with self.subTest(msg=msg):
                self.assertEqual(_image_limit_from_error(msg.encode()), 16384)

    def test_animated_input_is_not_flattened_into_a_single_frame(self):
        frames = [Image.open(io.BytesIO(sample_png(128))).convert('RGB'), Image.new('RGB',(128,128),'red')]
        buf = io.BytesIO()
        frames[0].save(buf,format='GIF',save_all=True,append_images=frames[1:])
        src = 'data:image/gif;base64,' + base64.b64encode(buf.getvalue()).decode()
        self.assertGreater(len(buf.getvalue()), 8192)
        self.assertEqual(image_normalize.normalize({'image_url': src},8192), ({'image_url': src},0))

    def test_all_inline_formats_fit_the_reported_limit(self):
        limit = 16384
        large = base64.b64encode(sample_png(128)).decode("ascii")
        remote = "https://images.example.invalid/sample.png"
        value = [
            {"image_url": {"url": "data:image/png;base64," + large}},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": large}},
            {"inline_data": {"mime_type": "image/png", "data": large}},
            {"inlineData": {"mimeType": "image/png", "data": large}},
            {"image_url": remote},
        ]
        result, changed = image_normalize.normalize(value, limit)
        self.assertEqual(changed, 4)
        self.assertEqual(result[4]["image_url"], remote)
        data_url = result[0]["image_url"]["url"]
        self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))
        encoded = [data_url.split(",", 1)[1]]
        for index, field, mime in ((1, "source", "media_type"), (2, "inline_data", "mime_type"), (3, "inlineData", "mimeType")):
            block = result[index][field]
            self.assertEqual(block[mime], "image/jpeg")
            encoded.append(block["data"])
        for data in encoded:
            raw = base64.b64decode(data)
            self.assertLessEqual(len(raw), limit)
            with Image.open(io.BytesIO(raw)) as image:
                self.assertEqual(image.format, "JPEG")
                image.load()

    def test_reported_limit_must_describe_the_image(self):
        self.assertIsNone(_image_limit_from_error(b'{"error":{"message":"Request body exceeds 16384 bytes"}}'))
        self.assertIsNone(_image_limit_from_error(b"Maximum request body size is 64 MB; image upload was rejected"))
        self.assertIsNone(_image_limit_from_error(b"Image resolution must be under 2048 pixels"))
        self.assertEqual(_image_limit_from_error(b"maximum image size of 16384 bytes"), 16384)
        self.assertEqual(_image_limit_from_error(b"Image must be smaller than 8192 bytes"), 8192)
        self.assertEqual(_image_limit_from_error(b"Image file is larger than 16384 bytes"), 16384)
        self.assertEqual(_image_limit_from_error(
            b'model "gpt-6.3-astra" rejects images larger than 1048576 bytes (got 2745238 bytes)'
        ), 1048576)
        self.assertEqual(_image_limit_from_error(b"limit is 512 bytes per image"), 512)
        self.assertIsNone(_image_limit_from_error(b"no limit for image size, got 4 MB"))
        self.assertIsNone(_image_limit_from_error(b"image is not limited, got 4 MB"))
        self.assertEqual(_image_limit_from_error(b"image exceeds 5 MB"), 5_000_000)

    def test_reject_unrelated_bytes_and_negated_limits(self):
        for message in (
            'Image upload rejected: request body exceeds 16384 bytes',
            'Maximum total image size is 16384 bytes',
            'All images combined must be under 16384 bytes',
            'Image resolution limit is 2048 pixels (file size 16384 bytes)',
            'Image dimensions exceed 2000 x 2000; received 16384 bytes',
            'Image size is not limited to 16384 bytes',
            'No maximum image size of 16384 bytes is enforced',
            'Unsupported format: got 16384 bytes per image',
            'Image exceeds the limit (got 16384 bytes)',
            'Images larger than 2048 pixels (got 16384 bytes)',
            '{"error":{"message":"Invalid image"},"metadata":{"limit":"16384 bytes"}}',
            '{"error":{"code":"invalid_image","message":"request limit is 16384 bytes"}}',
            'Image exceeds 0 bytes (got 16384 bytes)',
        ):
            with self.subTest(message=message):
                self.assertIsNone(_image_limit_from_error(message.encode()))


    def test_strict_single_image_equality_only_changes_the_retry_ceiling(self):
        from official_cpa_runtime import _image_retry_body
        raw = sample_png(128)
        limit = len(raw)
        url = 'data:image/png;base64,' + base64.b64encode(raw).decode()
        part = {'type': 'input_image', 'image_url': url}
        body = json.dumps({'input': [{'role': 'user', 'content': [part]}]}).encode()
        for cue in ('Image must be less than', 'Image must be smaller than', 'Image must be below',
                    'Each image must be under', '单张图片必须小于', 'Image must be <', '图片必须小于：'):
            message = f'{cue} {limit} bytes'
            with self.subTest(cue=cue):
                self.assertEqual(_image_limit_from_error(message.encode()), limit)
                rewritten = _image_retry_body(body, reason=json.dumps({'error': {'message': message}}))
                self.assertIsNotNone(rewritten)
                data = json.loads(rewritten)['input'][0]['content'][0]['image_url']
                self.assertLess(len(base64.b64decode(data.split(',')[1])), limit)
        for cue in ('Image must be at most', 'Image must be <=', 'Image must be ≤', '图片不得超过'):
            self.assertIsNone(_image_retry_body(body, reason=f'{cue} {limit} bytes'))
        self.assertIsNone(_image_retry_body(body, reason=f'Image must be below {limit}.2 bytes'))
        self.assertIsNone(_image_retry_body(body, reason=f'Image must be under {limit} bytes per request'))
        self.assertEqual(_image_limit_from_error(b'Image must be under 1.001 MB', for_retry=True), 1000999)
        self.assertEqual(_image_limit_from_error(b'Image must be below 1.000000001 MiB', for_retry=True), 1048576)
        self.assertEqual(_image_limit_from_error(b'Image must be below 16.000000000000000000000000001 KiB', for_retry=True), 16384)
        self.assertIsNone(_image_limit_from_error(b'Image must be below 1 byte', for_retry=True))

    def test_image_retry_keeps_limit_and_reason_call_contracts(self):
        import json
        from official_cpa_runtime import _image_retry_body
        part = {'type': 'input_image', 'image_url': 'data:image/png;base64,' + base64.b64encode(sample_png(128)).decode()}
        body = json.dumps({'input': [{'role': 'user', 'content': [part]}]}).encode()
        reason = b'Image exceeds 16384 bytes'
        rewritten, changed = _image_retry_body(body, limit=16384)
        self.assertEqual(changed, 1)
        self.assertEqual(rewritten, _image_retry_body(body, reason=reason))
        self.assertEqual(rewritten, _image_retry_body(body, reason))
        self.assertEqual(_image_retry_body(rewritten, 16384), (None, 0))
        self.assertEqual(_image_retry_body(body, 0), (None, 0))
        self.assertEqual(_image_retry_body(body, 1, reason=reason), (None, 0))
        self.assertIsNone(_image_retry_body(body, reason=b'no image limit'))

    def test_no_partial_or_state_bound_image_replay(self):
        import json
        from official_cpa_runtime import _image_retry_body
        picture = 'data:image/png;base64,' + base64.b64encode(sample_png(128)).decode('ascii')
        part = {'type': 'input_image', 'image_url': picture}
        payload = {'input': [{'role': 'user', 'content': [part]}]}
        reason = b'Image exceeds 16384 bytes'
        for binding in ({'store': True}, {'conversation': 'bound'}, {'previous_response_id': 'previous'}):
            with self.subTest(case=list(binding)):
                self.assertIsNone(_image_retry_body(json.dumps(dict(payload, **binding)).encode(), reason))
        payload['input'][0]['content'].append({'type': 'input_image', 'image_url':
            'data:image/png;base64,' + base64.b64encode(b'broken' * 5000).decode('ascii')})
        self.assertIsNone(_image_retry_body(json.dumps(payload).encode(), reason))

    def test_single_output_item_prevents_image_replay(self):
        import json
        from official_cpa_runtime import _image_error_frame
        for nested in (True, False):
            event = {'type': 'response.failed', 'response': {'error': {'message': 'Image exceeds 16384 bytes'}}}
            target = event['response'] if nested else event
            target['item'] = {'type': 'function_call', 'name': 'demo'}
            payload = json.dumps(event).encode()
            self.assertIsNone(_image_limit_from_error(payload))
            self.assertEqual(_image_error_frame(b'data: ' + payload + b'\n\n'), b'')

    def test_no_html_request_totals_or_partial_envelope(self):
        import json
        from official_cpa_runtime import _image_error_frame
        limit = 'Image exceeds 16384 bytes'
        for message in ('  <html><p>' + limit + '</p></html>', limit + ' per API request',
                        'Total upload: ' + limit, 'Image exceeds 16384 bytes across all attachments',
                        'Image exceeds 16384 bytes for all images combined'):
            with self.subTest(message=message):
                self.assertIsNone(_image_limit_from_error(message.encode()))
        event = {'type': 'response.failed', 'output_text': 'partial', 'response': {'error': {'message': limit}}}
        self.assertEqual(_image_error_frame(b'data: ' + json.dumps(event).encode() + b'\n\n'), b'')

    def test_positive_limit_with_explicit_scope(self):
        for message in ('Image exceeds the allowed maximum of 16384 bytes.',
                        'Each image must not exceed 16 KiB.', 'Max file size per image: 16KiB',
                        'The image size limit is 16,384 bytes (got 49,353 bytes).',
                        '单张图片大小不能超过 16 KiB，当前图片为 49353 bytes'):
            with self.subTest(message=message):
                self.assertEqual(_image_limit_from_error(message.encode()), 16384)

    def test_explicit_image_limits_parse_decimal_and_binary_units(self):
        cases = (
            (b"maximum image size of 1,024 KiB", 1024 * 1024),
            (b"image size limit: 1.5 MB", 1_500_000),
            (b"Maximum size of 2 MiB for each image", 2 * 1024 * 1024),
            (b"The limit is 512 KB per-image", 512_000),
            (b"The maximum is 0.5 GB per image", 500_000_000),
        )
        for message, expected in cases:
            with self.subTest(message=message.decode()):
                self.assertEqual(_image_limit_from_error(message), expected)

    def test_no_upstream_limit_means_inline_image_is_unchanged(self):
        source = "data:image/png;base64," + base64.b64encode(sample_png(128)).decode("ascii")
        request = {"image_url": source}
        result, changed = image_normalize.normalize(request)
        self.assertIs(result, request)
        self.assertEqual(changed, 0)
        self.assertEqual(result["image_url"], source)

    def test_an_encoding_still_over_the_cap_is_not_used(self):
        source = "data:image/png;base64," + base64.b64encode(sample_png(128, "RGBA")).decode("ascii")
        result, changed = image_normalize.normalize({"image_url": source}, 1024)
        self.assertEqual(changed, 0)
        self.assertEqual(result["image_url"], source)
